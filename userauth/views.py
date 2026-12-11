import random
import re
import logging
from django.db import connection
from django.contrib.auth.hashers import make_password, check_password
import requests
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status
from django.core.mail import send_mail, EmailMultiAlternatives
from django.conf import settings
import uuid
from datetime import datetime, timedelta
from .models import EmailOTP
from django.utils import timezone

# ------------------------------
# Generate unique referral code
# ------------------------------
def generate_referral_code():
    code = str(uuid.uuid4())[:8].upper()
    with connection.cursor() as cursor:
        while True:
            cursor.execute("SELECT user_id FROM users WHERE referral_code=%s", [code])
            if not cursor.fetchone():
                break
            code = str(uuid.uuid4())[:8].upper()
    return code

# ------------------------------
# Register View with Referral
# ------------------------------
@api_view(["POST"])
@permission_classes([AllowAny])
def register_view(request):
    name = request.data.get("name")
    email = request.data.get("email")
    password = request.data.get("password")
    phone = request.data.get("phone")
    role = request.data.get("accountType", "buyer")
    referral_code_input = request.data.get("referralCode")  # optional

    if not name or not email or not password or not phone:
        return Response({"error": "name, email, phone, and password are required"},
                        status=400)

    # ------------------ Password validation ------------------
    if len(password) < 8:
        return Response({"error": "Password must be at least 8 characters"}, status=400)
    if not re.search(r"[A-Z]", password):
        return Response({"error": "Password must contain at least one uppercase"}, status=400)
    if not re.search(r"[@$!%*?&]", password):
        return Response({"error": "Password must contain at least one special character (@$!%*?&)"}, status=400)

    # ------------------ Phone validation ------------------
    if not re.fullmatch(r"\d{10}", phone):
        return Response({"error": "Phone must be 10 digits"}, status=400)

    if role not in ["buyer", "maker"]:
        return Response({"error": "Invalid role"}, status=400)
    try:
        with connection.cursor() as cursor:
            # Check if user exists
            cursor.execute("SELECT user_id FROM users WHERE email=%s OR phone=%s", [email, phone])
            if cursor.fetchone():
                return Response({"error": "email or phone already exists"}, status=400)

            # Hash password
            hashed_pw = make_password(password)
            referral_code = generate_referral_code()
            referred_by = None
           # Check referral code input
            if referral_code_input:
                cursor.execute("SELECT user_id FROM users WHERE referral_code=%s", [referral_code_input])
                ref = cursor.fetchone()
                if ref:
                    referred_by = ref[0]
                
            # Insert new user
            cursor.execute(
                "INSERT INTO users (name, email, phone, password, role, referral_code, referred_by) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                [name, email, phone, hashed_pw, role, referral_code, referred_by]
            )
            new_user_id = cursor.lastrowid
           
            # ------------------ Reward logic ------------------
            if referred_by:
                cursor.execute("SELECT subscription_end_date, remaining_credits FROM users WHERE user_id=%s", [referred_by])
                plan = cursor.fetchone()
                
                if plan:
                    end_date, remaining_credits = plan
                    if end_date:
                        new_end_date = datetime.strptime(str(end_date), "%Y-%m-%d") + timedelta(days=15)
                        cursor.execute(
                            "UPDATE users SET subscription_end_date=%s, remaining_credits=%s WHERE user_id=%s",
                            [new_end_date.date(), remaining_credits + 10, referred_by]
                        )
                        
                # Reward for new user is pending
                cursor.execute(
                    "INSERT INTO referral_rewards (user_id, referrer_id) VALUES (%s,%s)",
                    [new_user_id, referred_by]
                )
                
            # Send welcome email
            subject = "Welcome to MachMate"
            message = f"""
            Hi {name},

            Welcome to MachMate 🎉

            We're excited to have you onboard. Start exploring machining services, 
            post your requirements, and connect with trusted partners.

            Regards,
            Team MachMate
            """
            send_mail(subject, message, "noreply@machmate.in", [email], fail_silently=False)
            
        return Response({"message": "User registered successfully", "role": role, "referral_code": referral_code}, status=201)

    except Exception as e:
        return Response({"error": str(e)}, status=500)



@api_view(["POST"])
@permission_classes([AllowAny])
def login_view(request):
    email = request.data.get("email")
    password = request.data.get("password")
    remember_me = request.data.get("remember_me", False)

    if not email or not password:
        return Response({"error": "Please provide email and password"},
                        status=status.HTTP_400_BAD_REQUEST)

    with connection.cursor() as cursor:
        cursor.execute("SELECT user_id, password, role FROM users WHERE email=%s", [email])
        user = cursor.fetchone()

        if not user:
            return Response({"error": "Invalid email or password"},
                            status=status.HTTP_401_UNAUTHORIZED)

        user_id, stored_password, role = user

        if not stored_password or not check_password(password, stored_password):
            return Response({"error": "Invalid email or password"},
                            status=status.HTTP_401_UNAUTHORIZED)

        # ✅ Session Handling
        request.session["user_id"] = user_id
        request.session["role"] = role
        # Keep users signed in across browser restarts until they explicitly log out.
        request.session.set_expiry(60 * 60 * 24 * 365 * 10)

    return Response({
        "message": "Login successful",
        "email": email,
        "role": role
    }, status=status.HTTP_200_OK)

# ✅ LOGOUT VIEW
@api_view(["POST"])
def logout_view(request):
    try:
        request.session.flush()
        return Response({"message": "Logged out successfully"},
                        status=status.HTTP_200_OK)
    except Exception as e:
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

# ✅ WHO AM I VIEW
@api_view(["GET"])
def me_view(request):
    user_id = request.session.get("user_id")
    role = request.session.get("role")

    if not user_id:
        return Response({"isAuthenticated": False}, status=status.HTTP_200_OK)

    return Response({
        "isAuthenticated": True,
        "user_id": user_id,
        "role": role
    }, status=status.HTTP_200_OK)

import re
from django.db import connection
from django.contrib.auth.hashers import make_password, check_password
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status

# ✅ GET USER PROFILE
@api_view(["GET"])
def get_user_profile(request):
    user_id = request.session.get("user_id")
    
    if not user_id:
        return Response({"error": "User not authenticated"}, 
                       status=status.HTTP_401_UNAUTHORIZED)

    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT user_id, name, email, phone, role, referral_code FROM users WHERE user_id=%s", 
                [user_id]
            )
            user = cursor.fetchone()
            
            if not user:
                return Response({"error": "User not found"}, 
                               status=status.HTTP_404_NOT_FOUND)
            
            # Convert to dictionary
            user_data = {
                "user_id": user[0],
                "name": user[1],
                "email": user[2],
                "phone": user[3],
                "role": user[4],
                "referral_code": user[5],
            }
            
        return Response(user_data, status=status.HTTP_200_OK)
        
    except Exception as e:
        return Response({"error": str(e)}, 
                       status=status.HTTP_500_INTERNAL_SERVER_ERROR)

# ✅ UPDATE USER PROFILE
@api_view(["PUT"])
def update_user_profile(request):
    user_id = request.session.get("user_id")
    
    if not user_id:
        return Response({"error": "User not authenticated"}, 
                       status=status.HTTP_401_UNAUTHORIZED)
    
    name = request.data.get("name")
    phone = request.data.get("phone")
    current_password = request.data.get("currentPassword")
    new_password = request.data.get("newPassword")
    confirm_password = request.data.get("confirmPassword")
    
    # Validate required fields
    if not name or not phone:
        return Response({"error": "Name and phone are required"}, 
                       status=status.HTTP_400_BAD_REQUEST)
    
    # Validate phone format
    if not re.fullmatch(r"\d{10}", phone):
        return Response({"error": "Phone must be 10 digits"}, 
                       status=status.HTTP_400_BAD_REQUEST)
    
    # Check if password change is requested
    changing_password = bool(current_password or new_password or confirm_password)
    
    if changing_password:
        if not current_password or not new_password or not confirm_password:
            return Response({"error": "All password fields are required for password change"}, 
                           status=status.HTTP_400_BAD_REQUEST)
        
        if new_password != confirm_password:
            return Response({"error": "New passwords do not match"}, 
                           status=status.HTTP_400_BAD_REQUEST)
        
        # Password validation
        if len(new_password) < 8:
            return Response({"error": "Password must be at least 8 characters"},
                           status=status.HTTP_400_BAD_REQUEST)
        if not re.search(r"[A-Z]", new_password):
            return Response({"error": "Password must contain at least one uppercase letter"},
                           status=status.HTTP_400_BAD_REQUEST)
        if not re.search(r"[@$!%*?&]", new_password):
            return Response({"error": "Password must contain at least one special character (@$!%*?&)"},
                           status=status.HTTP_400_BAD_REQUEST)

    try:
        with connection.cursor() as cursor:
            # Check if phone is already taken by another user
            cursor.execute(
                "SELECT user_id FROM users WHERE phone=%s AND user_id != %s", 
                [phone, user_id]
            )
            if cursor.fetchone():
                return Response({"error": "Phone number already in use"}, 
                               status=status.HTTP_400_BAD_REQUEST)
            
            # Verify current password if changing password
            if changing_password:
                cursor.execute(
                    "SELECT password FROM users WHERE user_id=%s", 
                    [user_id]
                )
                result = cursor.fetchone()
                
                if not result or not check_password(current_password, result[0]):
                    return Response({"error": "Current password is incorrect"}, 
                                   status=status.HTTP_400_BAD_REQUEST)
                
                # Update with password change
                hashed_password = make_password(new_password)
                cursor.execute(
                    "UPDATE users SET name=%s, phone=%s, password=%s WHERE user_id=%s",
                    [name, phone, hashed_password, user_id]
                )
            else:
                # Update without password change
                cursor.execute(
                    "UPDATE users SET name=%s, phone=%s WHERE user_id=%s",
                    [name, phone, user_id]
                )
            
        return Response({"message": "Profile updated successfully"}, 
                       status=status.HTTP_200_OK)
        
    except Exception as e:
        return Response({"error": str(e)}, 
                       status=status.HTTP_500_INTERNAL_SERVER_ERROR)

# ✅ CHANGE PASSWORD ONLY
@api_view(["POST"])
def change_password(request):
    user_id = request.session.get("user_id")
    
    if not user_id:
        return Response({"error": "User not authenticated"}, 
                       status=status.HTTP_401_UNAUTHORIZED)
    
    current_password = request.data.get("currentPassword")
    new_password = request.data.get("newPassword")
    confirm_password = request.data.get("confirmPassword")
    
    if not current_password or not new_password or not confirm_password:
        return Response({"error": "All password fields are required"}, 
                       status=status.HTTP_400_BAD_REQUEST)
    
    if new_password != confirm_password:
        return Response({"error": "New passwords do not match"}, 
                       status=status.HTTP_400_BAD_REQUEST)
    
    # Password validation
    if len(new_password) < 8:
        return Response({"error": "Password must be at least 8 characters"},
                       status=status.HTTP_400_BAD_REQUEST)
    if not re.search(r"[A-Z]", new_password):
        return Response({"error": "Password must contain at least one uppercase letter"},
                       status=status.HTTP_400_BAD_REQUEST)
    if not re.search(r"[@$!%*?&]", new_password):
        return Response({"error": "Password must contain at least one special character (@$!%*?&)"},
                       status=status.HTTP_400_BAD_REQUEST)

    try:
        with connection.cursor() as cursor:
            # Verify current password
            cursor.execute(
                "SELECT password FROM users WHERE user_id=%s", 
                [user_id]
            )
            result = cursor.fetchone()
            
            if not result or not check_password(current_password, result[0]):
                return Response({"error": "Current password is incorrect"}, 
                               status=status.HTTP_400_BAD_REQUEST)
            
            # Update password
            hashed_password = make_password(new_password)
            cursor.execute(
                "UPDATE users SET password=%s WHERE user_id=%s",
                [hashed_password, user_id]
            )
            cursor.execute(
                "SELECT name, email FROM users WHERE user_id=%s",
                [user_id]
            )
            result = cursor.fetchone()

            if result:
                name, email = result[0], result[1]
            subject = "Your MachMate Password Has Been Reset"
            message = f"""
                Hi {name},

                Your MachMate account password has been successfully reset.

                If this was you, no further action is needed ✅
                If you did not request this change, please contact our support team immediately.

                Stay secure,
                Team MachMate
                """
            send_mail(subject, message, "noreply@machmate.in", [email], fail_silently=False)
            
        return Response({"message": "Password changed successfully"}, 
                       status=status.HTTP_200_OK)
        
    except Exception as e:
        return Response({"error": str(e)}, 
                       status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        
import random
import re
import json
from django.db import connection
from django.contrib.auth.hashers import make_password, check_password
from django.core.mail import send_mail
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status

# ------------------------------
# OTP Storages
# ------------------------------
otp_storage = {}          # Used for signup flow

# ------------------------------
# ------------------------------ Existing Signup OTP FLOW ------------------------------
# ------------------------------

@api_view(["POST"])
@permission_classes([AllowAny])
def send_phone_otp(request):
    phone = request.data.get("phone")
    if not phone:
        return Response({"success": False, "message": "Phone is required"}, status=400)

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT user_id FROM users WHERE phone=%s", [phone])
            if cursor.fetchone():
                return Response({"success": False, "message": "Phone number already exists"}, status=400)

        otp = str(random.randint(100000, 999999))
        otp_storage[phone] = otp
        msg_response = send_sms_otp(phone, otp)
        if msg_response.get("type") == "success":
            return Response({"success": True, "message": "OTP sent successfully"}, status=200)
        else:
            return Response({"success": False, "message": "Failed to send OTP"}, status=500)

    except Exception as e:
        return Response({"success": False, "message": str(e)}, status=500)

@api_view(["POST"])
@permission_classes([AllowAny])
def verify_phone_otp(request):
    phone = request.data.get("phone")
    otp = request.data.get("otp")
    if not phone or not otp:
        return Response({"success": False, "error": "Phone and OTP are required"}, status=400)

    if phone in otp_storage and otp_storage[phone] == otp:
        del otp_storage[phone]
        return Response({"success": True, "message": "Phone verified successfully"}, status=200)
    return Response({"success": False, "error": "Invalid OTP"}, status=400)


@api_view(["POST"])
@permission_classes([AllowAny])
def send_email_otp(request):
    email = request.data.get("email")
    if not email:
        return Response({"success": False, "message": "Email is required"}, status=400)

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT user_id FROM users WHERE email=%s", [email])
            if cursor.fetchone():
                return Response({"success": False, "message": "Email already exists"}, status=400)

        otp = str(random.randint(100000, 999999))
        otp_storage[email] = otp

        send_mail(
            'Your MachMate Verification Code',
            f'Your OTP for verification is: {otp}',
            'noreply@machmate.in',
            [email],
            fail_silently=False,
        )
        EmailOTP.objects.update_or_create(
            email=email,
            defaults={"otp": otp, "created_at": timezone.now()}
        )
        return Response({"success": True, "message": "OTP sent successfully"}, status=200)
    except Exception as e:
        return Response({"success": False, "message": str(e)}, status=500)


@api_view(["POST"])
@permission_classes([AllowAny])
def verify_email_otp(request):
    email = request.data.get("email", "").strip().lower()
    otp = str(request.data.get("otp")).strip()

    if not email or not otp:
        return Response({"success": False, "error": "Email and OTP are required"}, status=400)

    try:
        record = EmailOTP.objects.get(email=email)

        # ⏱ Expiry check (5 minutes)
        if timezone.now() - record.created_at > timedelta(minutes=5):
            record.delete()
            return Response({"success": False, "error": "OTP expired"}, status=400)

        if record.otp == otp:
            record.delete()
            return Response({"success": True, "message": "Email verified successfully"}, status=200)

        return Response({"success": False, "error": "Invalid OTP"}, status=400)

    except EmailOTP.DoesNotExist:
        return Response({"success": False, "error": "OTP not found"}, status=400)


# ------------------------------
# Email only password reset flow
# ------------------------------

logger = logging.getLogger(__name__)

def send_password_reset_code(email, otp):
    subject = "Your MachMate password reset code"
    text = (
        f"Your MachMate password reset code is {otp}.\n\n"
        "This code expires in 5 minutes. If you did not request a password reset, "
        "you can ignore this email."
    )
    html = f'''<!doctype html><html><body style="margin:0;background:#f3f6fa;font-family:Arial,sans-serif;color:#172a3a">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f3f6fa;padding:32px 12px"><tr><td align="center">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;background:#fff;border-radius:16px;overflow:hidden;border:1px solid #e3eaf0">
      <tr><td style="padding:28px 34px;background:#172d40;color:#fff"><div style="font-size:22px;font-weight:700;letter-spacing:-.5px">machmate<span style="color:#72a3ff">.</span></div><div style="margin-top:9px;color:#b9c8d2;font-size:12px;letter-spacing:2px">ACCOUNT SECURITY</div></td></tr>
      <tr><td style="padding:34px"><div style="font-size:26px;line-height:1.25;font-weight:700">Let’s get you back to work.</div><p style="margin:14px 0 24px;color:#60717d;font-size:15px;line-height:1.7">Use the secure code below to reset your MachMate password.</p>
      <div style="padding:19px 12px;background:#f1f6ff;border:1px solid #dbe8ff;border-radius:12px;text-align:center;color:#2366d8;font-size:34px;font-weight:700;letter-spacing:10px">{otp}</div>
      <p style="margin:18px 0 0;color:#60717d;font-size:14px;line-height:1.7"><strong>This code expires in 5 minutes.</strong> For your security, never share it with anyone.</p>
      <div style="height:1px;background:#e8edf1;margin:26px 0 18px"></div><p style="margin:0;color:#87949c;font-size:12px;line-height:1.7">If you didn’t request this change, you can safely ignore this email. Your password will stay the same.</p></td></tr>
      <tr><td style="padding:18px 34px;background:#f8fafb;color:#87949c;font-size:12px">MachMate · Built for better making</td></tr></table></td></tr></table></body></html>'''
    # Use the authenticated SMTP identity as sender; Gmail rejects unverified From aliases.
    from_email = settings.EMAIL_HOST_USER
    if not settings.EMAIL_HOST or not settings.EMAIL_HOST_USER or not settings.EMAIL_HOST_PASSWORD or not from_email:
        raise RuntimeError("Email delivery is not configured on the server.")
    message = EmailMultiAlternatives(subject, text, from_email, [email])
    message.attach_alternative(html, "text/html")
    message.send(fail_silently=False)


@api_view(["POST"])
@permission_classes([AllowAny])
def forgot_send_email_otp(request):
    email = (request.data.get("email") or "").strip().lower()
    if not email:
        return Response({"success": False, "message": "Email is required"}, status=400)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT user_id FROM users WHERE LOWER(email)=%s", [email])
            if not cursor.fetchone():
                return Response({"success": False, "message": "Email does not exist"}, status=404)
        otp = f"{random.randint(0, 999999):06d}"
        # Deliver first so a failed SMTP attempt never leaves an unusable code behind.
        send_password_reset_code(email, otp)
        EmailOTP.objects.update_or_create(email=email, defaults={"otp": otp, "created_at": timezone.now()})
        return Response({"success": True, "message": "OTP sent successfully"}, status=200)
    except Exception as e:
        logger.exception("Could not deliver password reset email")
        return Response({"success": False, "message": "We couldn’t send the reset email right now. Please try again shortly or contact support."}, status=503)

@api_view(["POST"])
@permission_classes([AllowAny])
def forgot_verify_email_otp(request):
    email = (request.data.get("email") or "").strip().lower()
    otp = str(request.data.get("otp") or "").strip()
    if not email or not otp:
        return Response({"success": False, "error": "Email and OTP are required"}, status=400)
    try:
        record = EmailOTP.objects.get(email=email)
    except EmailOTP.DoesNotExist:
        return Response({"success": False, "message": "OTP not found. Please request a new code."}, status=400)
    if timezone.now() - record.created_at > timedelta(minutes=5):
        record.delete()
        return Response({"success": False, "message": "OTP expired. Please request a new code."}, status=400)
    if record.otp == otp:
        # Keep the OTP until reset_password consumes it.
        return Response({"success": True, "message": "Email verified successfully"}, status=200)
    return Response({"success": False, "message": "Invalid OTP"}, status=400)


from django.views.decorators.csrf import csrf_exempt

import json, re
from django.http import JsonResponse
from django.contrib.auth.hashers import make_password
from django.views.decorators.csrf import csrf_exempt
from django.db import connection
@csrf_exempt
def reset_password(request):
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            email = data.get("email")
            otp = str(data.get("otp") or "").strip()
            new_password = data.get("new_password")

            if not new_password or not email:
                return JsonResponse({"success": False, "message": "Missing fields"}, status=400)

            email = email.strip().lower()
            try:
                otp_record = EmailOTP.objects.get(email=email)
            except EmailOTP.DoesNotExist:
                return JsonResponse({"success": False, "message": "Please request a current OTP first"}, status=400)
            if timezone.now() - otp_record.created_at > timedelta(minutes=5):
                otp_record.delete()
                return JsonResponse({"success": False, "message": "OTP expired. Please request a new code."}, status=400)
            if not otp or otp_record.otp != otp:
                return JsonResponse({"success": False, "message": "Invalid OTP"}, status=400)

            # ✅ password validation
            if len(new_password) < 8:
                return JsonResponse({"success": False, "message": "Password must be at least 8 characters"}, status=400)
            if not re.search(r"[A-Z]", new_password):
                return JsonResponse({"success": False, "message": "Password must contain at least one uppercase letter"}, status=400)
            if not re.search(r"[@$!%*?&]", new_password):
                return JsonResponse({"success": False, "message": "Password must contain at least one special character"}, status=400)

            # ✅ hash password
            hashed_password = make_password(new_password)

            # ✅ update DB
            with connection.cursor() as cursor:
                cursor.execute("UPDATE users SET password = %s WHERE LOWER(email) = %s", [hashed_password, email])

            subject = "Your MachMate Password Has Been Reset"
            message = f"""
                Hello User,

                Your MachMate account password has been successfully reset.

                If this was you, no further action is needed ✅
                If you did not request this change, please contact our support team immediately.

                Stay secure,
                Team MachMate
                """
            send_mail(subject, message, settings.EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL, [email], fail_silently=True)
            EmailOTP.objects.filter(email=email).delete()
        
            return JsonResponse({"success": True, "message": "Password reset successful"})

        except Exception as e:
            return JsonResponse({"success": False, "message": str(e)}, status=500)

    return JsonResponse({"success": False, "message": "Invalid request method"}, status=405)

def send_sms_otp(phone, otp):
    """
    Send OTP via MSG91 V5 API
    """
    url = "https://api.msg91.com/api/v5/otp"
    payload = {
        "template_id": settings.MSG91_TEMPLATE_ID,  # Must be valid
        "mobile": "91"+phone,                             # Include country code like "919104513411"
        "otp": otp
    }
    headers = {
        "authkey": settings.MSG91_AUTH_KEY,
        "Content-Type": "application/json"
    }

    response = requests.post(url, json=payload, headers=headers)
    return response.json()
