import json
import razorpay # type: ignore
import datetime
import html
import logging
import threading
from django.shortcuts import render
from django.contrib import messages
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db import connection, transaction
from django.conf import settings
from django.views.decorators.http import require_http_methods
from django.core.mail import EmailMultiAlternatives
from dotenv import load_dotenv
import os

load_dotenv()

MSG91_AUTH_KEY = os.getenv("MSG91_AUTH_KEY")
INTEGRATED_NUMBER = os.getenv("INTEGRATED_NUMBER")
logger = logging.getLogger(__name__)


# Setup Razorpay client
razorpay_client = razorpay.Client(
    auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
)

# Updated prices with multiple periods
PRICES = {
    'basic': {
        '1_month': 49900,     # ₹499
        '3_months': 142000,   # ₹1,420
        '6_months': 264000,   # ₹2,640
        '12_months': 479000,  # ₹4,790
    },
    'pro': {
        '1_month': 149900,    # ₹1,499
        '3_months': 427000,   # ₹4,270
        '6_months': 790000,   # ₹7,900
        '12_months': 1439000, # ₹14,390
    },
    'premium': {
        '1_month': 349900,    # ₹3,499
        '3_months': 995000,   # ₹9,950
        '6_months': 1848000,  # ₹18,480
        '12_months': 3359000, # ₹33,590
    }
}

# Credits allocation per plan
CREDITS = {
    'basic': 10,
    'pro': 100,
    'premium': 9999
}

# Period in days
PERIOD_DAYS = {
    '1_month': 30,
    '3_months': 90,
    '6_months': 180,
    '12_months': 365
}

PERIOD_MONTHS = {'1_month': 1, '3_months': 3, '6_months': 6, '12_months': 12}


def encode_plan_period(plan, period):
    return f"{plan}|{period}"


def decode_plan_period(value):
    parts = (value or "").split("|", 1)
    plan = parts[0]
    period = parts[1] if len(parts) == 2 else None
    return plan, period


def period_for_amount(plan, amount):
    """Recover a legacy-table billing period from the exact stored charge."""
    if plan not in PRICES or amount is None:
        return None
    try:
        charged_paise = round(float(amount) * 100)
    except (TypeError, ValueError):
        return None
    for period, price in PRICES[plan].items():
        if charged_paise == price:
            return period
    return None


def send_plan_email(email, subject, title, intro, details=(), outro=""):
    """Send a branded HTML receipt; email outages must not reverse a payment."""
    if not email:
        logger.warning("Skipping subscription email with no customer email: %s", subject)
        return
    esc = html.escape
    rows = "".join(
        f'<tr><td style="padding:9px 0;color:#697783">{esc(str(label))}</td>'
        f'<td style="padding:9px 0;text-align:right;font-weight:700;color:#182b3a">{esc(str(value))}</td></tr>'
        for label, value in details
    )
    html_body = f"""<!doctype html><html><body style="margin:0;background:#f2f5f7;font-family:Arial,sans-serif;color:#182b3a">
    <div style="max-width:600px;margin:28px auto;background:#fff;border:1px solid #e2e8ec;border-radius:16px;overflow:hidden">
      <div style="padding:24px 30px;background:#172b3c;color:#fff"><div style="font-size:13px;letter-spacing:2px;color:#b7c8d3">MACHMATE · BILLING</div><div style="font-size:25px;font-weight:700;margin-top:9px">{esc(title)}</div></div>
      <div style="padding:28px 30px"><p style="font-size:16px;line-height:1.6;margin:0 0 14px">{esc(intro)}</p>
      <table style="width:100%;border-collapse:collapse;margin:18px 0">{rows}</table>
      <p style="font-size:14px;line-height:1.7;color:#5b6973;margin:16px 0 0">{esc(outro)}</p>
      <div style="margin-top:25px;padding-top:17px;border-top:1px solid #e8edf0;font-size:12px;color:#83909a">If you have a question about this payment, reply to this email or contact MachMate support.</div></div>
    </div></body></html>"""
    text_body = "\n".join([title, "", intro, "", *[f"{label}: {value}" for label, value in details], "", outro])
    try:
        message = EmailMultiAlternatives(
            subject,
            text_body,
            settings.DEFAULT_FROM_EMAIL or settings.EMAIL_HOST_USER,
            [email],
        )
        message.attach_alternative(html_body, "text/html")
        message.send(fail_silently=False)
    except Exception:
        logger.exception("Could not send subscription email: %s", subject)


def send_plan_email_async(*args, **kwargs):
    # Webhook responses must return promptly; SMTP is allowed to fail separately.
    threading.Thread(target=send_plan_email, args=args, kwargs=kwargs, daemon=True).start()


def add_subscription_period(user_id, subscription_id, plan, period, payment_id, amount, initial=False):
    """Idempotently activate or renew the account for one paid billing cycle."""
    now = datetime.datetime.now()
    today = datetime.date.today()
    days = PERIOD_DAYS[period]
    credits = CREDITS[plan] * max(1, days // 30)
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT plan, remaining_credits, subscription_end_date, email, name FROM users WHERE user_id=%s FOR UPDATE",
                [user_id],
            )
            user = cursor.fetchone()
            if not user:
                raise ValueError("Subscription account was not found")
            cursor.execute(
                "SELECT razorpay_payment_id, status FROM subscription_transactions WHERE user_id=%s AND razorpay_payment_id=%s LIMIT 1",
                [user_id, payment_id],
            )
            if cursor.fetchone():
                return {"duplicate": True, "email": user[3], "name": user[4], "end_date": user[2], "credits": user[1] or 0}

            current_end = user[2]
            start_date = current_end + datetime.timedelta(days=1) if current_end and current_end >= today else today
            base_date = current_end if current_end and current_end >= today else today
            end_date = base_date + datetime.timedelta(days=days)
            updated_credits = (user[1] or 0) + credits

            cursor.execute(
                "SELECT razorpay_order_id, status FROM subscription_transactions WHERE user_id=%s AND razorpay_order_id=%s LIMIT 1",
                [user_id, subscription_id],
            )
            initial_transaction = cursor.fetchone()
            if initial_transaction and initial_transaction[1] in {"authorization_pending", "pending"}:
                cursor.execute(
                    "UPDATE subscription_transactions SET plan=%s, razorpay_payment_id=%s, status='success', amount=%s, updated_at=%s WHERE user_id=%s AND razorpay_order_id=%s",
                    [plan, payment_id, float(amount), now, user_id, subscription_id],
                )
            else:
                cursor.execute(
                    "INSERT INTO subscription_transactions (user_id, plan, amount, razorpay_order_id, razorpay_payment_id, status, created_at) VALUES (%s,%s,%s,%s,%s,'success',%s)",
                    [user_id, plan, float(amount), f"payment_{payment_id}", payment_id, now],
                )
            cursor.execute(
                "UPDATE users SET plan=%s, remaining_credits=%s, subscription_start_date=%s, subscription_end_date=%s, razorpay_subscription_id=%s WHERE user_id=%s",
                [plan, updated_credits, start_date, end_date, subscription_id, user_id],
            )
            return {"duplicate": False, "email": user[3], "name": user[4], "end_date": end_date, "credits": updated_credits}


@csrf_exempt
@require_http_methods(["GET"])
def user_subscription(request):
    user_id = request.session.get("user_id")
    if not user_id:
        return JsonResponse({'error': 'User not authenticated'}, status=401)
    with connection.cursor() as cursor:
        cursor.execute("SELECT plan, remaining_credits, subscription_start_date, subscription_end_date, razorpay_subscription_id FROM users WHERE user_id=%s", [user_id])
        row = cursor.fetchone()
    if not row:
        return JsonResponse({'error': 'User not found'}, status=404)
    period, status = None, None
    if row[4]:
        with connection.cursor() as cursor:
            cursor.execute("SELECT plan, status, amount FROM subscription_transactions WHERE razorpay_order_id=%s AND user_id=%s ORDER BY created_at DESC LIMIT 1", [row[4], user_id])
            transaction_row = cursor.fetchone()
        if transaction_row:
            stored_plan, period = decode_plan_period(transaction_row[0])
            period = period or period_for_amount(stored_plan, transaction_row[2])
            status = transaction_row[1]
    active = bool(row[3] and row[3] >= datetime.date.today())
    remote_status = None
    cancel_at_cycle_end = False
    if row[4]:
        try:
            remote = razorpay_client.subscription.fetch(row[4])
            remote_status = remote.get('status')
            cancel_at_cycle_end = bool(remote.get('cancel_at_cycle_end'))
        except Exception:
            logger.exception("Could not fetch subscription status for user %s", user_id)
    return JsonResponse({'plan': row[0], 'period': period, 'remaining_credits': row[1] or 0,
        'start_date': str(row[2]) if row[2] else None, 'end_date': str(row[3]) if row[3] else None,
        'subscription_id': row[4], 'subscription_status': remote_status or status,
        'auto_renew': bool(row[4] and remote_status not in {'cancelled', 'completed', 'expired'}),
        'cancel_at_cycle_end': cancel_at_cycle_end, 'is_active': active})


@csrf_exempt
@require_http_methods(["POST"])
def create_payment(request):
    user_id = request.session.get("user_id")
    if not user_id:
        return JsonResponse({'error': 'User not authenticated'}, status=401)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT role, name, email, phone, razorpay_subscription_id, subscription_end_date FROM users WHERE user_id=%s", [user_id])
            user = cursor.fetchone()
        if not user or user[0] != 'maker':
            return JsonResponse({'error': 'Subscription plans are available to maker accounts only'}, status=403)
        data = json.loads(request.body)
        plan = data.get('plan')
        period = data.get('period')
        if not plan or not period:
            return JsonResponse({'error': 'Plan and period parameters are required'}, status=400)
        if plan not in PRICES or period not in PRICES[plan]:
            return JsonResponse({'error': 'Invalid plan or period'}, status=400)
        if user[4] and user[5] and user[5] >= datetime.date.today():
            try:
                old = razorpay_client.subscription.fetch(user[4])
                if old.get('status') not in {'cancelled', 'completed', 'expired'}:
                    return JsonResponse({'error': 'An active subscription already exists. Cancel it at cycle end before starting another plan.'}, status=409)
            except Exception:
                return JsonResponse({'error': 'Your existing subscription status could not be confirmed. Please contact support before purchasing again.'}, status=409)
        amount = PRICES[plan][period]
        plan_id = os.getenv(f"RZ_PLAN_{plan.upper()}_{period.upper()}")
        try:
            if not plan_id:
                remote_plan = razorpay_client.plan.create({'period': 'monthly', 'interval': PERIOD_MONTHS[period],
                    'item': {'name': f'MachMate {plan.title()} - {period.replace("_", " ")}', 'amount': amount, 'currency': 'INR'},
                    'notes': {'plan': plan, 'period': period}})
                plan_id = remote_plan['id']
            subscription = razorpay_client.subscription.create({'plan_id': plan_id,
                'total_count': max(1, min(100, 360 // PERIOD_MONTHS[period])), 'quantity': 1, 'customer_notify': 1,
                'notes': {'user_id': str(user_id), 'plan': plan, 'period': period}})
        except Exception as e:
            logger.exception("Razorpay subscription creation failed")
            return JsonResponse({'error': f'Razorpay subscription setup failed: {str(e)}'}, status=502)
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO subscription_transactions (user_id,plan,amount,razorpay_order_id,status,created_at) VALUES (%s,%s,%s,%s,'pending',%s)",
                [user_id, plan, amount / 100, subscription['id'], datetime.datetime.now()])
            cursor.execute("UPDATE users SET razorpay_subscription_id=%s WHERE user_id=%s", [subscription['id'], user_id])
        send_plan_email_async(user[2], 'MachMate plan authorization started', 'Complete your plan setup',
            f"Hi {user[1] or 'there'}, your MachMate {plan.title()} plan setup has started. Complete Razorpay checkout to authorize recurring payments.",
            [('Plan', plan.title()), ('Billing period', period.replace('_', ' ')), ('Charge per cycle', f'₹{amount/100:,.2f}')],
            'Your plan activates after Razorpay confirms the first payment. You can cancel future renewals from Plans.')
        return JsonResponse({
            'subscription_id': subscription['id'], 'amount': amount, 'currency': 'INR',
            'key_id': settings.RAZORPAY_KEY_ID, 'customer': {'name': user[1] or '', 'email': user[2] or '', 'contact': user[3] or ''}
        })
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON data'}, status=400)
    except Exception as e:
        logger.exception("Could not create subscription")
        return JsonResponse({'error': f'Server error: {str(e)}'}, status=500)


@csrf_exempt
@require_http_methods(["POST"])
def verify_payment(request):
    user_id = request.session.get("user_id")
    if not user_id:
        return JsonResponse({'error': 'User not authenticated'}, status=401)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT role, email, name FROM users WHERE user_id=%s", [user_id])
            role_row = cursor.fetchone()
        if not role_row or role_row[0] != 'maker':
            return JsonResponse({'error': 'Subscription plans are available to maker accounts only'}, status=403)
        data = json.loads(request.body)
        subscription_id = data.get('razorpay_subscription_id')
        razorpay_payment_id = data.get('razorpay_payment_id')
        razorpay_signature = data.get('razorpay_signature')
        if not all([subscription_id, razorpay_payment_id, razorpay_signature]):
            return JsonResponse({'error': 'Missing required parameters'}, status=400)
        with connection.cursor() as cursor:
            cursor.execute("SELECT plan, status, amount FROM subscription_transactions WHERE razorpay_order_id=%s AND user_id=%s", [subscription_id, user_id])
            txn = cursor.fetchone()
            cursor.execute("SELECT razorpay_subscription_id FROM users WHERE user_id=%s", [user_id])
            saved = cursor.fetchone()
        if not txn or not saved or saved[0] != subscription_id:
            return JsonResponse({'success': False, 'error': 'Subscription setup was not found'}, status=404)
        plan, period = decode_plan_period(txn[0])
        period = period or period_for_amount(plan, txn[2])
        if plan not in PRICES or period not in PRICES[plan]:
            return JsonResponse({'success': False, 'error': 'Subscription plan details are invalid'}, status=400)
        try:
            razorpay_client.utility.verify_subscription_payment_signature({'razorpay_payment_id': razorpay_payment_id,
                'razorpay_subscription_id': subscription_id, 'razorpay_signature': razorpay_signature})
        except Exception:
            return JsonResponse({'success': False, 'error': 'Payment verification failed'}, status=400)
        try:
            payment = razorpay_client.payment.fetch(razorpay_payment_id)
            amount = float(payment['amount']) / 100
        except Exception:
            amount = PRICES[plan][period] / 100
        result = add_subscription_period(user_id, subscription_id, plan, period, razorpay_payment_id, amount, initial=True)
        if not result['duplicate']:
            try:
                apply_pending_referral_reward(user_id)
            except Exception:
                logger.exception("Could not apply pending referral reward")
            send_plan_email_async(role_row[1], f"MachMate {plan.title()} plan payment confirmed", 'Your plan is active',
                f"Hi {role_row[2] or 'there'}, your {plan.title()} plan payment was received and your subscription is active.",
                [('Plan', plan.title()), ('Billing cycle', period.replace('_', ' ')), ('Payment', f'₹{amount:,.2f}'),
                 ('Payment reference', razorpay_payment_id), ('Valid through', str(result['end_date'])), ('Credits available', result['credits'])],
                'Your subscription will renew automatically on the selected billing cycle until you cancel it.')
        return JsonResponse({
            'success': True, 
            'message': 'Subscription payment verified.', 'end_date': str(result['end_date']), 'remaining_credits': result['credits']
        })
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON data'}, status=400)
    except Exception as e:
        logger.exception("Subscription payment verification failed")
        return JsonResponse({'error': f'Server error: {str(e)}'}, status=500)


@csrf_exempt
@require_http_methods(["POST"])
def cancel_subscription(request):
    user_id = request.session.get("user_id")
    if not user_id:
        return JsonResponse({'error': 'User not authenticated'}, status=401)
    with connection.cursor() as cursor:
        cursor.execute("SELECT role, name, email, plan, razorpay_subscription_id, subscription_end_date FROM users WHERE user_id=%s", [user_id])
        user = cursor.fetchone()
    if not user or user[0] != 'maker':
            return JsonResponse({'error': 'Subscription plans are available to maker accounts only'}, status=403)
    subscription_id = user[4]
    if not subscription_id:
        return JsonResponse({'success': False, 'error': 'No renewable subscription was found. Please contact support for legacy plan changes.'}, status=409)
    with connection.cursor() as cursor:
        cursor.execute("SELECT plan FROM subscription_transactions WHERE user_id=%s AND razorpay_order_id=%s ORDER BY created_at DESC LIMIT 1", [user_id, subscription_id])
        txn = cursor.fetchone()
    try:
        remote = razorpay_client.subscription.fetch(subscription_id)
        if remote.get('status') not in {'cancelled', 'completed', 'expired'} and not remote.get('cancel_at_cycle_end'):
            razorpay_client.subscription.cancel(subscription_id, {'cancel_at_cycle_end': 1})
    except Exception as e:
        logger.exception("Could not schedule subscription cancellation")
        return JsonResponse({'success': False, 'error': f'Could not cancel automatic renewal: {str(e)}'}, status=502)
    send_plan_email_async(user[2], 'MachMate automatic renewal cancelled', 'Renewal cancellation scheduled',
        f"Hi {user[1] or 'there'}, automatic renewal for your {user[3]} plan has been turned off.",
        [('Plan', str(user[3]).title()), ('Access through', str(user[5] or 'the current paid period')), ('Subscription', subscription_id)],
        'Your plan and remaining credits stay available through the end of the paid period. No further renewal charge is intended.')
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO subscription_transactions (user_id,plan,amount,razorpay_order_id,status,created_at) VALUES (%s,%s,0,%s,'cancelled',%s)",
            [user_id, txn[0] if txn else user[3], f"cancel_{subscription_id}_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}", datetime.datetime.now()])
    return JsonResponse({'success': True, 'cancel_at_cycle_end': True, 'end_date': str(user[5]) if user[5] else None,
        'message': 'Automatic renewal cancelled. Your plan remains active through the paid period.'})


@csrf_exempt
@require_http_methods(["POST"])
def razorpay_webhook(request):
    secret = getattr(settings, 'RAZORPAY_WEBHOOK_SECRET', '')
    signature = request.headers.get('X-Razorpay-Signature', '')
    if not secret:
        logger.error("Razorpay webhook secret is not configured")
        return JsonResponse({'error': 'Webhook is not configured'}, status=503)
    try:
        razorpay_client.utility.verify_webhook_signature(request.body.decode('utf-8'), signature, secret)
    except Exception:
        return JsonResponse({'error': 'Invalid webhook signature'}, status=400)
    try:
        body = json.loads(request.body)
        event = body.get('event', '')
        payload = body.get('payload', {})
        sub = (payload.get('subscription', {}) or {}).get('entity', {}) or {}
        payment = (payload.get('payment', {}) or {}).get('entity', {}) or {}
        subscription_id = sub.get('id') or payment.get('subscription_id')
        if not subscription_id:
            return JsonResponse({'received': True})
        with connection.cursor() as cursor:
            cursor.execute("SELECT user_id, email, name, plan, remaining_credits, subscription_end_date FROM users WHERE razorpay_subscription_id=%s LIMIT 1", [subscription_id])
            user = cursor.fetchone()
            cursor.execute("SELECT plan, status, amount FROM subscription_transactions WHERE razorpay_order_id=%s LIMIT 1", [subscription_id])
            txn = cursor.fetchone()
        if not user:
            logger.warning("Webhook subscription not linked to account: %s", subscription_id)
            return JsonResponse({'received': True})
        plan, period = decode_plan_period(txn[0] if txn else '')
        if txn:
            period = period or period_for_amount(plan, txn[2])
        if event == 'subscription.charged':
            payment_id = payment.get('id')
            if not payment_id:
                return JsonResponse({'error': 'Missing payment reference'}, status=400)
            if plan not in PRICES or period not in PRICES[plan]:
                plan, period = sub.get('notes', {}).get('plan'), sub.get('notes', {}).get('period')
            if plan in PRICES and period not in PRICES[plan]:
                period = period_for_amount(plan, float(payment.get('amount', 0)) / 100)
            if plan not in PRICES or period not in PRICES[plan]:
                logger.error("Could not identify plan for charged subscription %s", subscription_id)
                return JsonResponse({'error': 'Plan details missing'}, status=400)
            amount = float(payment.get('amount', PRICES[plan][period])) / 100
            result = add_subscription_period(user[0], subscription_id, plan, period, payment_id, amount)
            if not result['duplicate']:
                first_payment = txn and txn[1] in {'authorization_pending', 'pending'}
                subject = f"MachMate {plan.title()} plan payment confirmed" if first_payment else f"MachMate {plan.title()} renewal successful"
                title = 'Your plan is active' if first_payment else 'Your renewal payment succeeded'
                intro = f"Hi {user[2] or 'there'}, your {plan.title()} plan payment was received and your subscription is active." if first_payment else f"Hi {user[2] or 'there'}, your automatic {plan.title()} plan renewal was charged successfully."
                send_plan_email_async(user[1], subject, title,
                    intro,
                    [('Plan', plan.title()), ('Billing cycle', period.replace('_', ' ')), ('Payment', f'₹{amount:,.2f}'),
                     ('Payment reference', payment_id), ('Valid through', str(result['end_date'])), ('Credits available', result['credits'])],
                    'This message is your renewal receipt. Contact support if you do not recognize the charge.')
        elif event in {'subscription.pending', 'subscription.halted'}:
            state = 'payment retry pending' if event.endswith('pending') else 'automatic renewal halted'
            send_plan_email_async(user[1], f"MachMate subscription: {state}", 'Action needed for your plan payment',
                f"Hi {user[2] or 'there'}, Razorpay reported that the automatic payment for your MachMate plan needs attention ({state}).",
                [('Plan', str(user[3]).title()), ('Current access through', str(user[5] or 'not available')), ('Subscription', subscription_id)],
                'Please update or retry your payment method in Razorpay Checkout/support. Access remains governed by your paid-through date; we have not added renewal credits for this failed charge.')
            event_id = request.headers.get('X-Razorpay-Event-Id') or f"{event}_{subscription_id}_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM subscription_transactions WHERE razorpay_order_id=%s LIMIT 1", [f'event_{event_id}'])
                if not cursor.fetchone():
                    cursor.execute("INSERT INTO subscription_transactions (user_id,plan,amount,razorpay_order_id,status,created_at) VALUES (%s,%s,0,%s,%s,%s)",
                        [user[0], txn[0] if txn else user[3], f'event_{event_id}', 'failed' if event == 'subscription.halted' else 'pending', datetime.datetime.now()])
        elif event == 'subscription.cancelled':
            event_id = request.headers.get('X-Razorpay-Event-Id') or f"cancelled_{subscription_id}"
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM subscription_transactions WHERE razorpay_order_id=%s LIMIT 1", [f'event_{event_id}'])
                if not cursor.fetchone():
                    cursor.execute("INSERT INTO subscription_transactions (user_id,plan,amount,razorpay_order_id,status,created_at) VALUES (%s,%s,0,%s,'cancelled',%s)",
                        [user[0], txn[0] if txn else user[3], f'event_{event_id}', datetime.datetime.now()])
                cursor.execute("UPDATE users SET plan='none', subscription_start_date=NULL, subscription_end_date=NULL, remaining_credits=0, razorpay_subscription_id=NULL WHERE user_id=%s", [user[0]])
            send_plan_email_async(user[1], 'MachMate subscription ended', 'Your plan has ended',
                f"Hi {user[2] or 'there'}, your MachMate {user[3]} subscription has ended and future renewals are stopped.",
                [('Plan', str(user[3]).title()), ('Subscription', subscription_id)], 'You can choose a plan again from the Plans page.')
        return JsonResponse({'received': True})
    except Exception:
        logger.exception("Could not process Razorpay subscription webhook")
        return JsonResponse({'error': 'Webhook processing failed'}, status=500)


@csrf_exempt
@require_http_methods(["GET"])
def check_credits(request):
    """Check if user has credits available"""
    user_id = request.session.get("user_id")
    
    if not user_id:
        return JsonResponse({'error': 'User not authenticated'}, status=401)

    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT remaining_credits, subscription_end_date 
            FROM users WHERE user_id = %s
        """, [user_id])
        row = cursor.fetchone()
        
        if row:
            remaining_credits = row[0]
            end_date = row[1]
            
            # Check if subscription is still active
            is_active = end_date and end_date >= datetime.date.today()
            has_credits = remaining_credits > 0 and is_active
            
            return JsonResponse({
                'has_credits': has_credits,
                'remaining_credits': remaining_credits,
                'is_active': is_active,
                'end_date': str(end_date) if end_date else None
            })
        
    return JsonResponse({'error': 'User not found'}, status=404)


@csrf_exempt
@require_http_methods(["POST"])
def use_credit(request):
    """Use one credit (e.g., when user uploads a quotation)"""
    user_id = request.session.get("user_id")
    
    if not user_id:
        return JsonResponse({'error': 'User not authenticated'}, status=401)

    try:
        with connection.cursor() as cursor:
            # First check if user has an active subscription with credits
            cursor.execute("""
                SELECT plan, remaining_credits, subscription_end_date 
                FROM users 
                WHERE user_id = %s
            """, [user_id])
            
            user_data = cursor.fetchone()
            
            if not user_data:
                return JsonResponse({'error': 'User not found'}, status=404)
            
            plan, remaining_credits, end_date = user_data
            
            # Check if user has an active subscription
            if plan == 'none' or not end_date:
                return JsonResponse({'success': False, 'error': 'No active subscription found'}, status=400)
            
            # Check if subscription is still valid
            if end_date < datetime.date.today():
                return JsonResponse({'success': False, 'error': 'Subscription has expired'}, status=400)
            
            # Check if user has credits available
            if remaining_credits <= 0:
                return JsonResponse({'success': False, 'error': 'No credits available'}, status=400)
            
            # Deduct one credit
            cursor.execute("""
                UPDATE users
                SET remaining_credits = remaining_credits - 1
                WHERE user_id = %s AND remaining_credits > 0
            """, [user_id])
            
            # Fetch updated credits
            cursor.execute("SELECT remaining_credits FROM users WHERE user_id = %s", [user_id])
            result = cursor.fetchone()
            
            if result:
                remaining_credits = result[0]
                return JsonResponse({
                    'success': True,
                    'remaining_credits': remaining_credits,
                    'message': 'Credit used successfully'
                })
            else:
                return JsonResponse({'success': False, 'error': 'Failed to deduct credit'}, status=500)
                
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Server error: {str(e)}'}, status=500)


@csrf_exempt
@require_http_methods(["GET"])
def subscription_history(request):
    """Get user's subscription transaction history"""
    user_id = request.session.get("user_id")
    
    if not user_id:
        return JsonResponse({'error': 'User not authenticated'}, status=401)

    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT plan, amount, status, created_at, razorpay_order_id, razorpay_payment_id
            FROM subscription_transactions 
            WHERE user_id = %s 
            ORDER BY created_at DESC
            LIMIT 200
        """, [user_id])
        
        transactions = []
        for row in cursor.fetchall():
            plan, period = decode_plan_period(row[0])
            period = period or period_for_amount(plan, row[1])
            transactions.append({
                'plan': plan,
                'period': period,
                'amount': float(row[1]),
                'status': row[2],
                'created_at': str(row[3]),
                'order_id': row[4],
                'payment_id': row[5],
                'reference': row[5] or row[4],
                'receipt_available': bool(row[2] == 'success' and row[5]),
            })

    return JsonResponse({'transactions': transactions})


def apply_pending_referral_reward(user_id):
    """Apply referral rewards when user subscribes"""
    with connection.cursor() as cursor:
        # Check if user has pending referral reward
        cursor.execute("""
            SELECT referrer_id FROM referral_rewards 
            WHERE user_id = %s AND applied = 0
        """, [user_id])
        row = cursor.fetchone()
        
        if row:
            referrer_id = row[0]

            # Reward for the new user: +15 days and +10 credits
            cursor.execute("""
                SELECT subscription_end_date, remaining_credits FROM users WHERE user_id=%s
            """, [user_id])
            plan_data = cursor.fetchone()
            
            if plan_data:
                end_date, remaining_credits = plan_data
                if end_date:
                    new_end_date = end_date + datetime.timedelta(days=15)
                else:
                    new_end_date = datetime.date.today() + datetime.timedelta(days=15)

                cursor.execute("""
                    UPDATE users SET 
                        subscription_end_date=%s,
                        remaining_credits=%s
                    WHERE user_id=%s
                """, [new_end_date, remaining_credits + 10, user_id])

            # Reward for the referrer: +15 days and +10 credits
            cursor.execute("""
                SELECT subscription_end_date, remaining_credits FROM users WHERE user_id=%s
            """, [referrer_id])
            ref_data = cursor.fetchone()
            
            if ref_data:
                ref_end_date, ref_credits = ref_data
                if ref_end_date:
                    new_ref_end_date = ref_end_date + datetime.timedelta(days=15)
                else:
                    new_ref_end_date = datetime.date.today() + datetime.timedelta(days=15)

                cursor.execute("""
                    UPDATE users SET 
                        subscription_end_date=%s,
                        remaining_credits=%s
                    WHERE user_id=%s
                """, [new_ref_end_date, ref_credits + 10, referrer_id])

            # Mark referral reward as applied
            cursor.execute("""
                UPDATE referral_rewards SET applied=1 WHERE user_id=%s AND referrer_id=%s
            """, [user_id, referrer_id])


@csrf_exempt
@require_http_methods(["GET", "POST"])
def add_subscription(request):
    """Manual subscription addition page"""
    
    if request.method == "POST":
        email = request.POST.get("email")
        plan = request.POST.get("plan")
        amount = request.POST.get("amount")
        start_date = request.POST.get("start_date")
        end_date = request.POST.get("end_date")
        credits_override = request.POST.get("credits")

        if not all([email, plan, amount, start_date, end_date]):
            messages.error(request, "All fields are required")
            return render(request, "subscription/add_subscription.html")

        try:
            with connection.cursor() as cursor:
                # Check if user exists
                cursor.execute("SELECT user_id, remaining_credits FROM users WHERE email = %s", [email])
                user = cursor.fetchone()

                if not user:
                    messages.error(request, "User with this email does not exist")
                    return render(request, "subscription/add_subscription.html")

                user_id = user[0]
                current_credits = user[1]

                # Determine credits to add
                if credits_override and credits_override.strip():
                     new_credits_val = int(credits_override)
                     credits_to_add = new_credits_val
                     new_total_credits =  credits_to_add
                else:
                    # Default implementation: give 1 plan worth of credits if not specified? 
                    # Re-reading: "implied check if I assign plan I should probably assign credits".
                    # Let's use the constant table.
                    base_credits = CREDITS.get(plan, 0)
                    start = datetime.datetime.strptime(start_date, '%Y-%m-%d').date()
                    end = datetime.datetime.strptime(end_date, '%Y-%m-%d').date()
                    days = (end - start).days
                    # If period is small, give base credits. If multiple months, multiply? 
                    # Simplicity: Just give base credits * months.
                    months = max(1, days // 30)
                    credits_to_add = base_credits * months
                    new_total_credits = credits_to_add

                # Update User
                cursor.execute("""
                    UPDATE users
                    SET plan = %s,
                        remaining_credits = %s,
                        subscription_start_date = %s,
                        subscription_end_date = %s
                    WHERE user_id = %s
                """, [plan, new_total_credits, start_date, end_date, user_id])

                # Log Transaction
                cursor.execute("""
                    INSERT INTO subscription_transactions 
                    (user_id, plan, amount, razorpay_order_id, razorpay_payment_id, status, created_at)
                    VALUES (%s, %s, %s, %s, %s, 'success', %s)
                """, [user_id, plan, amount, 'MANUAL_ENTRY', 'MANUAL_ENTRY', datetime.datetime.now()])

                messages.success(request, f"Subscription added for {email}. Credits added: {credits_to_add}")
                
        except Exception as e:
            messages.error(request, f"Error: {str(e)}")

    return render(request, "subscription/add_subscription.html")
