import random
import re
import logging
from django.db import connection, transaction
from django.db.models import Q
from django.contrib.sessions.models import Session
from django.contrib.auth.hashers import make_password, check_password
import requests
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status
from django.core.mail import send_mail
from django.conf import settings
import uuid
from datetime import datetime, timedelta
from .models import EmailOTP, PhoneOTP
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
        verified_phone = PhoneOTP.objects.filter(
            phone=phone,
            purpose=PhoneOTP.PURPOSE_SIGNUP,
            verified_at__isnull=False,
        ).first()
        if not verified_phone or timezone.now() - verified_phone.verified_at > timedelta(minutes=30):
            return Response({"error": "Verify your phone number before creating your account."}, status=400)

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
            PhoneOTP.objects.filter(phone=phone, purpose=PhoneOTP.PURPOSE_SIGNUP).delete()
           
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
            send_mail(subject, message, "noreply@machmate.in", [email], fail_silently=True)
            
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
# ------------------------------
# ------------------------------ Existing Signup OTP FLOW ------------------------------
# ------------------------------

@api_view(["POST"])
@permission_classes([AllowAny])
def send_phone_otp(request):
    phone = normalize_indian_phone(request.data.get("phone"))
    if not phone:
        return Response({"success": False, "message": "Enter a valid 10-digit phone number."}, status=400)

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT user_id FROM users WHERE phone=%s", [phone])
            if cursor.fetchone():
                return Response({"success": False, "message": "Phone number already exists"}, status=400)

        otp = f"{random.randint(0, 999999):06d}"
        PhoneOTP.objects.update_or_create(
            phone=phone,
            purpose=PhoneOTP.PURPOSE_SIGNUP,
            defaults={"otp": otp, "verified_at": None, "created_at": timezone.now()},
        )
        try:
            send_whatsapp_otp(phone, otp)
        except Exception:
            PhoneOTP.objects.filter(phone=phone, purpose=PhoneOTP.PURPOSE_SIGNUP).delete()
            raise
        return Response({"success": True, "message": "Verification code sent to your WhatsApp."}, status=200)

    except Exception:
        logger.exception("Could not send signup phone verification code")
        return Response({"success": False, "message": "Could not send a WhatsApp code. Please try again or contact support."}, status=503)

@api_view(["POST"])
@permission_classes([AllowAny])
def verify_phone_otp(request):
    phone = normalize_indian_phone(request.data.get("phone"))
    otp = str(request.data.get("otp") or "").strip()
    if not phone or not otp:
        return Response({"success": False, "error": "Phone and OTP are required"}, status=400)
    try:
        record = PhoneOTP.objects.get(phone=phone, purpose=PhoneOTP.PURPOSE_SIGNUP)
    except PhoneOTP.DoesNotExist:
        return Response({"success": False, "message": "Request a new phone verification code."}, status=400)
    if timezone.now() - record.created_at > timedelta(minutes=5):
        record.delete()
        return Response({"success": False, "message": "Code expired. Request a new one."}, status=400)
    if record.otp != otp:
        return Response({"success": False, "message": "Invalid code."}, status=400)
    record.verified_at = timezone.now()
    record.save(update_fields=["verified_at"])
    return Response({"success": True, "message": "Phone number verified successfully."}, status=200)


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
    # Mirror SGI-CRM's working sender configuration and Django mail call.
    from_email = getattr(settings, "DEFAULT_FROM_EMAIL", None) or "machmate.contact@gmail.com"
    send_mail(
        subject=subject,
        message=text,
        html_message=html,
        from_email=from_email,
        recipient_list=[email],
        fail_silently=False,
    )


@api_view(["POST"])
@permission_classes([AllowAny])
def forgot_send_phone_otp(request):
    phone = normalize_indian_phone(request.data.get("phone"))
    if not phone:
        return Response({"success": False, "message": "Enter a valid 10-digit phone number."}, status=400)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT user_id FROM users WHERE phone=%s", [phone])
            if not cursor.fetchone():
                return Response({"success": False, "message": "No account is linked to this phone number. If your account has no phone number, contact support to update it."}, status=404)
        otp = f"{random.randint(0, 999999):06d}"
        PhoneOTP.objects.update_or_create(
            phone=phone,
            purpose=PhoneOTP.PURPOSE_PASSWORD_RESET,
            defaults={"otp": otp, "verified_at": None, "created_at": timezone.now()},
        )
        try:
            send_whatsapp_otp(phone, otp)
        except Exception:
            PhoneOTP.objects.filter(phone=phone, purpose=PhoneOTP.PURPOSE_PASSWORD_RESET).delete()
            raise
        return Response({"success": True, "message": "Password reset code sent to your WhatsApp."}, status=200)
    except Exception:
        logger.exception("Could not send password reset phone OTP")
        return Response({"success": False, "message": "Could not send a WhatsApp code. Please try again or contact support."}, status=503)


@api_view(["POST"])
@permission_classes([AllowAny])
def forgot_verify_phone_otp(request):
    phone = normalize_indian_phone(request.data.get("phone"))
    otp = str(request.data.get("otp") or "").strip()
    if not phone or not otp:
        return Response({"success": False, "message": "Phone number and code are required."}, status=400)
    try:
        record = PhoneOTP.objects.get(phone=phone, purpose=PhoneOTP.PURPOSE_PASSWORD_RESET)
    except PhoneOTP.DoesNotExist:
        return Response({"success": False, "message": "Request a new password reset code."}, status=400)
    if timezone.now() - record.created_at > timedelta(minutes=5):
        record.delete()
        return Response({"success": False, "message": "Code expired. Request a new one."}, status=400)
    if record.otp != otp:
        return Response({"success": False, "message": "Invalid code."}, status=400)
    record.verified_at = timezone.now()
    record.save(update_fields=["verified_at"])
    return Response({"success": True, "message": "Phone number verified successfully."}, status=200)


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
            phone = normalize_indian_phone(data.get("phone"))
            otp = str(data.get("otp") or "").strip()
            new_password = data.get("new_password")

            if not new_password or not phone:
                return JsonResponse({"success": False, "message": "Missing fields"}, status=400)

            try:
                otp_record = PhoneOTP.objects.get(phone=phone, purpose=PhoneOTP.PURPOSE_PASSWORD_RESET)
            except PhoneOTP.DoesNotExist:
                return JsonResponse({"success": False, "message": "Please request a current OTP first"}, status=400)
            if timezone.now() - otp_record.created_at > timedelta(minutes=5):
                otp_record.delete()
                return JsonResponse({"success": False, "message": "OTP expired. Please request a new code."}, status=400)
            if not otp or otp_record.otp != otp:
                return JsonResponse({"success": False, "message": "Invalid OTP"}, status=400)
            if not otp_record.verified_at:
                return JsonResponse({"success": False, "message": "Verify your phone code before resetting your password."}, status=400)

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
                cursor.execute("UPDATE users SET password = %s WHERE phone = %s", [hashed_password, phone])

            subject = "Your MachMate Password Has Been Reset"
            message = f"""
                Hello User,

                Your MachMate account password has been successfully reset.

                If this was you, no further action is needed ✅
                If you did not request this change, please contact our support team immediately.

                Stay secure,
                Team MachMate
                """
            user_email = None
            with connection.cursor() as cursor:
                cursor.execute("SELECT email FROM users WHERE phone=%s", [phone])
                row = cursor.fetchone()
                if row:
                    user_email = row[0]
            if user_email:
                send_mail(subject, message, settings.EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL, [user_email], fail_silently=True)
            PhoneOTP.objects.filter(phone=phone, purpose=PhoneOTP.PURPOSE_PASSWORD_RESET).delete()
        
            return JsonResponse({"success": True, "message": "Password reset successful"})

        except Exception as e:
            return JsonResponse({"success": False, "message": str(e)}, status=500)

    return JsonResponse({"success": False, "message": "Invalid request method"}, status=405)

@api_view(["POST"])
def send_account_deletion_otp(request):
    user_id = request.session.get("user_id")
    password = str(request.data.get("password") or "")
    if not user_id:
        return Response({"error": "Please log in again before deleting your account."}, status=401)
    if not password:
        return Response({"error": "Enter your password to request the deletion code."}, status=400)
    with connection.cursor() as cursor:
        cursor.execute("SELECT phone, password FROM users WHERE user_id=%s", [user_id])
        account = cursor.fetchone()
    if not account or not check_password(password, account[1] or ""):
        return Response({"error": "Your password is incorrect."}, status=400)
    phone = normalize_indian_phone(account[0])
    if not phone:
        return Response({"error": "A valid phone number is not available on this account. Update your profile first."}, status=400)

    previous = PhoneOTP.objects.filter(phone=phone, purpose=PhoneOTP.PURPOSE_ACCOUNT_DELETION).first()
    if previous and timezone.now() - previous.created_at < timedelta(seconds=45):
        return Response({"error": "Please wait before requesting another code."}, status=429)
    otp = f"{random.randint(0, 999999):06d}"
    PhoneOTP.objects.update_or_create(
        phone=phone,
        purpose=PhoneOTP.PURPOSE_ACCOUNT_DELETION,
        defaults={"otp": otp, "verified_at": None, "created_at": timezone.now()},
    )
    try:
        send_whatsapp_otp(phone, otp)
    except Exception:
        PhoneOTP.objects.filter(phone=phone, purpose=PhoneOTP.PURPOSE_ACCOUNT_DELETION).delete()
        logger.exception("Could not send account deletion OTP")
        return Response({"error": "Could not send a WhatsApp verification code. Please try again."}, status=503)
    return Response({"success": True, "message": "A deletion code was sent to the phone number on your account."})


@api_view(["POST"])
def delete_account(request):
    user_id = request.session.get("user_id")
    password = str(request.data.get("password") or "")
    otp = str(request.data.get("otp") or "").strip()
    if not user_id:
        return Response({"error": "Please log in again before deleting your account."}, status=401)
    if not password or not otp:
        return Response({"error": "Your password and phone verification code are both required."}, status=400)

    with connection.cursor() as cursor:
        cursor.execute("SELECT email, phone, password, razorpay_subscription_id FROM users WHERE user_id=%s", [user_id])
        account = cursor.fetchone()
    if not account:
        request.session.flush()
        return Response({"success": True, "message": "Account deleted."})
    phone = normalize_indian_phone(account[1])
    if not check_password(password, account[2] or ""):
        return Response({"error": "Your password is incorrect."}, status=400)
    if not phone:
        return Response({"error": "A valid phone number is not available on this account."}, status=400)
    try:
        code = PhoneOTP.objects.get(phone=phone, purpose=PhoneOTP.PURPOSE_ACCOUNT_DELETION)
    except PhoneOTP.DoesNotExist:
        return Response({"error": "Request a new account deletion code first."}, status=400)
    if timezone.now() - code.created_at > timedelta(minutes=5):
        code.delete()
        return Response({"error": "The deletion code expired. Request a new one."}, status=400)
    if code.otp != otp:
        code.delete()
        return Response({"error": "The deletion code is incorrect. Request a new one."}, status=400)

    subscription_id = account[3]
    if subscription_id:
        try:
            from subscription.views import razorpay_client
            remote = razorpay_client.subscription.fetch(subscription_id)
            if remote.get("status") not in {"cancelled", "completed", "expired"}:
                razorpay_client.subscription.cancel(subscription_id, {"cancel_at_cycle_end": 0})
        except Exception:
            logger.exception("Could not cancel Razorpay subscription before account deletion")
            return Response({"error": "The recurring plan could not be cancelled. Your account was kept. Please try again or contact support."}, status=502)

    try:
        from buyer.models import ProjectActivity, SavedProject, SavedSearch
        cloud_assets = set()
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT work_id FROM listed_work WHERE user_id=%s FOR UPDATE", [user_id])
                project_ids = [row[0] for row in cursor.fetchall()]
                cursor.execute("SELECT pdf_report, image_url FROM listed_work WHERE user_id=%s", [user_id])
                cloud_assets.update((value, "raw" if "/raw/upload/" in value else "image") for row in cursor.fetchall() for value in row if isinstance(value, str) and "res.cloudinary.com" in value)
                if project_ids:
                    project_marks = ",".join(["%s"] * len(project_ids))
                    cursor.execute(f"SELECT pdf_quotation FROM quotation WHERE maker_id=%s OR work_id IN ({project_marks})", [user_id, *project_ids])
                    cloud_assets.update((row[0], "raw") for row in cursor.fetchall() if isinstance(row[0], str) and "res.cloudinary.com" in row[0])
                    cursor.execute("SELECT pdf_report FROM completed_work WHERE user_id=%s OR maker_id=%s", [user_id, user_id])
                    cloud_assets.update((row[0], "raw") for row in cursor.fetchall() if isinstance(row[0], str) and "res.cloudinary.com" in row[0])
                    cursor.execute(
                        f"SELECT quotation_id FROM quotation WHERE maker_id=%s OR work_id IN ({project_marks}) FOR UPDATE",
                        [user_id, *project_ids],
                    )
                else:
                    cursor.execute("SELECT pdf_quotation FROM quotation WHERE maker_id=%s", [user_id])
                    cloud_assets.update((row[0], "raw") for row in cursor.fetchall() if isinstance(row[0], str) and "res.cloudinary.com" in row[0])
                    cursor.execute("SELECT pdf_report FROM completed_work WHERE user_id=%s OR maker_id=%s", [user_id, user_id])
                    cloud_assets.update((row[0], "raw") for row in cursor.fetchall() if isinstance(row[0], str) and "res.cloudinary.com" in row[0])
                    cursor.execute("SELECT quotation_id FROM quotation WHERE maker_id=%s FOR UPDATE", [user_id])
                quotation_ids = [row[0] for row in cursor.fetchall()]

                if project_ids:
                    marks = ",".join(["%s"] * len(project_ids))
                    cursor.execute(f"DELETE FROM completed_work WHERE user_id=%s OR maker_id=%s OR quotation_id IN (SELECT quotation_id FROM quotation WHERE work_id IN ({marks}))", [user_id, user_id, *project_ids])
                else:
                    cursor.execute("DELETE FROM completed_work WHERE user_id=%s OR maker_id=%s", [user_id, user_id])
                if quotation_ids:
                    marks = ",".join(["%s"] * len(quotation_ids))
                    cursor.execute(f"DELETE FROM completed_work WHERE quotation_id IN ({marks})", quotation_ids)
                if project_ids:
                    ProjectActivity.objects.filter(Q(actor_user_id=user_id) | Q(work_id__in=project_ids)).delete()
                else:
                    ProjectActivity.objects.filter(actor_user_id=user_id).delete()
                SavedProject.objects.filter(user_id=user_id).delete()
                SavedSearch.objects.filter(user_id=user_id).delete()
                cursor.execute("DELETE FROM quotation WHERE maker_id=%s", [user_id])
                if project_ids:
                    marks = ",".join(["%s"] * len(project_ids))
                    cursor.execute(f"DELETE FROM quotation WHERE work_id IN ({marks})", project_ids)
                    cursor.execute(f"DELETE FROM listed_work WHERE work_id IN ({marks})", project_ids)
                cursor.execute("DELETE FROM maker_company_details WHERE maker_id=%s", [user_id])
                cursor.execute("DELETE FROM subscription_transactions WHERE user_id=%s", [user_id])
                cursor.execute("DELETE FROM referral_rewards WHERE user_id=%s OR referrer_id=%s", [user_id, user_id])
                cursor.execute("DELETE FROM whatsapp_queue WHERE phone=%s", [phone])
                cursor.execute("DELETE FROM users WHERE user_id=%s", [user_id])
            PhoneOTP.objects.filter(phone=phone).delete()
            EmailOTP.objects.filter(email__iexact=account[0]).delete()
    except Exception:
        logger.exception("Could not remove MachMate account data for user %s", user_id)
        return Response({"error": "Account data could not be fully removed. Nothing was deleted; please try again or contact support."}, status=500)

    # Remove uploaded account files from Cloudinary after the relational data commits.
    from urllib.parse import urlparse
    from cloudinary.uploader import destroy
    for asset_url, resource_type in cloud_assets:
        try:
            path = urlparse(asset_url).path
            if "/upload/" not in path:
                continue
            public_path = path.split("/upload/", 1)[1]
            parts = public_path.split("/")
            if parts and re.fullmatch(r"v\d+", parts[0]):
                parts = parts[1:]
            public_id = "/".join(parts)
            if resource_type == "image":
                public_id = re.sub(r"\.[^./]+$", "", public_id)
            if public_id:
                destroy(public_id, resource_type=resource_type, invalidate=True)
        except Exception:
            logger.exception("Could not remove a Cloudinary asset for deleted user %s", user_id)

    # Revoke this account's other active Django sessions as well.
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator(chunk_size=500):
        try:
            if str(session.get_decoded().get("user_id")) == str(user_id):
                session.delete()
        except Exception:
            session.delete()
    request.session.flush()
    return Response({"success": True, "message": "Your MachMate account and associated records have been deleted."})


def normalize_indian_phone(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if re.fullmatch(r"\d{10}", digits) else None


def send_whatsapp_otp(phone: str, otp: str):
    """Send through NinzaSMS and also attempt the VPS WhatsApp bot."""
    if not settings.NINZASMS_API_KEY or not settings.NINZASMS_SENDER_ID:
        raise RuntimeError("NinzaSMS API key or sender ID is not configured.")

    headers = {
        "authorization": settings.NINZASMS_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {
        "sender_id": settings.NINZASMS_SENDER_ID,
        "variables_values": otp,
        "numbers": phone,
    }

    ninza_result = None
    try:
        response = requests.post(
            settings.NINZASMS_URL,
            json=payload,
            headers=headers,
            timeout=10,
        )
        response.raise_for_status()
        ninza_result = response.json()
        logger.info("NinzaSMS accepted a phone OTP request")
    except (requests.exceptions.RequestException, ValueError) as exc:
        logger.warning("NinzaSMS phone OTP request failed: %s", exc)

    # Attempt the VPS WhatsApp bot on both the primary success and failure paths.
    whatsapp_result = send_wa_msg_via_vps(phone, otp)
    if ninza_result is None and whatsapp_result is None:
        raise RuntimeError("Neither NinzaSMS nor the VPS WhatsApp bot accepted the OTP.")
    return {"ninzasms": ninza_result is not None, "vps_whatsapp": whatsapp_result is not None}


def send_wa_msg_via_vps(phone: str, otp: str):
    message = f"Your MachMate verification code is {otp}. It expires in 5 minutes. Do not share it with anyone."
    payload = {"number": f"91{phone}", "message": message}
    try:
        response = requests.post(settings.WHATSAPP_BOT_URL, json=payload, timeout=10)
        response.raise_for_status()
        try:
            result = response.json()
        except ValueError:
            result = {"accepted": True}
        logger.info("VPS WhatsApp bot accepted a phone OTP request")
        return result
    except requests.exceptions.RequestException as exc:
        logger.warning("VPS WhatsApp OTP request failed: %s", exc)
        return None
