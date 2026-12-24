from datetime import timezone
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db import connection, transaction
import json
from django.views.decorators.http import require_http_methods
from django.core.mail import send_mail
import requests
from dotenv import load_dotenv
import os
from .models import ProjectActivity

load_dotenv()

MSG91_AUTH_KEY = os.getenv("MSG91_AUTH_KEY")
INTEGRATED_NUMBER = os.getenv("INTEGRATED_NUMBER")
TEMPLATE_NAME = os.getenv("TEMPLATE_NAME")


# Helper to execute SELECT queries
def fetch_all(query, params=()):
    with connection.cursor() as cursor:
        cursor.execute(query, params)
        columns = [col[0] for col in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

# Helper to execute INSERT/UPDATE/DELETE
def execute_query(query, params=()):
    with connection.cursor() as cursor:
        cursor.execute(query, params)
        return cursor.lastrowid

def get_projects(request):
    try:
        user_id = request.session.get("user_id")
        if not user_id:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        query = """
            SELECT work_id AS id,
                   title AS name,
                   description,
                   estimated_price AS minPrice,
                   estimated_price AS maxPrice,
                   estimated_date AS estimatedDate,
                   address,
                   state,
                   city,
                   pdf_report AS pdfUrl,
                   status
            FROM listed_work
            WHERE user_id=%s AND status='Active'
        """
        projects = fetch_all(query, [user_id])
        return JsonResponse(projects, safe=False)
    except Exception as e:
        print("Error in get_projects:", e)
        return JsonResponse({"error": str(e)}, status=500)


@csrf_exempt
def create_project(request):
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    try:
        user_id = request.session.get("user_id")
        if not user_id:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        # Access form fields
        name = request.POST.get("name")
        description = request.POST.get("description")
        maxPrice = request.POST.get("maxPrice")
        estimatedDate = request.POST.get("estimatedDate")
        address = request.POST.get("address")
        state = request.POST.get("state")
        city = request.POST.get("city")

        if not all([name, description, maxPrice, estimatedDate, address, state, city]):
            return JsonResponse({"error": "Please complete all required project details."}, status=400)
        try:
            maxPrice = float(maxPrice)
            if maxPrice <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return JsonResponse({"error": "Budget must be a number greater than zero."}, status=400)

        # Handle PDF upload if provided
        pdf_file = request.FILES.get("pdf")
        pdf_url = ""
        if pdf_file:
            if pdf_file.size > 10 * 1024 * 1024:
                return JsonResponse({"error": "The drawing must be 10 MB or smaller."}, status=400)
            if pdf_file.content_type != "application/pdf":
                return JsonResponse({"error": "Please upload a PDF drawing."}, status=400)
            try:
                result = cloudinary.uploader.upload(pdf_file, resource_type="raw")
                pdf_url = result.get("secure_url", "")
            except Exception as e:
                print("Project drawing upload failed:", e)
                return JsonResponse({"error": "The drawing could not be uploaded. Please try again."}, status=502)

        query = """
            INSERT INTO listed_work
            (user_id, title, description, estimated_price, estimated_date, address, state, city, pdf_report)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        whatsapp_msg = f"""

🛠 *Project Title:* {name}

📝 *Description:* {description}

💰 *Estimated Budget:* ₹{maxPrice}

📅 *Expected Completion:* {estimatedDate}

📍 *Location:* {city}, {state}


🤝 If you are interested in this project, please visit our site machmate.in

— Team MachMate
        """
        work_id = execute_query(query, [user_id, name, description, maxPrice, estimatedDate, address, state, city, pdf_url])
        ProjectActivity.objects.create(work_id=work_id, actor_user_id=user_id, actor_role="buyer", event_type="project_created", detail="Project posted")
        try:
            notify_vendors_bulk(whatsapp_msg)
        except Exception as e:
            # Project creation must succeed even when the optional notification queue is unavailable.
            print("Could not queue project notifications:", e)
        return JsonResponse({"message": "Project created", "pdf_url": pdf_url}, status=201)
    except Exception as e:
        print("Error in create_project:", e)
        return JsonResponse({"error": "Could not create the project. Please try again."}, status=500)

def notify_vendors_bulk(base_message):
    vendors = fetch_all("SELECT phone, name FROM users WHERE role='maker'")

    values = [
        (base_message, v["phone"], v["name"])
        for v in vendors
    ]

    query = """
        INSERT INTO whatsapp_queue (message, phone, user_name)
        VALUES (%s, %s, %s)
    """

    with connection.cursor() as cursor:
        cursor.executemany(query, values)

@csrf_exempt
def update_project(request, project_id):
    if request.method == "POST":  # Changed from PUT to POST
        try:
            user_id = request.session.get("user_id")
            if not user_id:
                return JsonResponse({"error": "Unauthorized"}, status=401)
            owner = fetch_all("SELECT user_id FROM listed_work WHERE work_id=%s", [project_id])
            if not owner or str(owner[0]["user_id"]) != str(user_id):
                return JsonResponse({"error": "Not authorized"}, status=403)
            # Now request.POST will be populated automatically
            name = request.POST.get("name")
            description = request.POST.get("description")
            maxPrice = request.POST.get("maxPrice")
            estimatedDate = request.POST.get("estimatedDate")
            address = request.POST.get("address")
            state = request.POST.get("state")
            city = request.POST.get("city")
            
            # Handle file upload if present
            pdf_url = None
            if 'pdf' in request.FILES:
                pdf_file = request.FILES['pdf']
                # Upload to Cloudinary like in create_project
                result = cloudinary.uploader.upload(
                    pdf_file,
                    resource_type="raw"  # Required for PDF/other non-image files
                )
                pdf_url = result.get("secure_url", "")
            
            # Build the SQL query based on whether we have a new PDF
            if pdf_url:
                query = """
                    UPDATE listed_work
                    SET title=%s, description=%s, estimated_price=%s, estimated_date=%s,
                        address=%s, state=%s, city=%s, pdf_report=%s
                    WHERE work_id=%s
                """
                params = [
                    name, description, maxPrice, estimatedDate, 
                    address, state, city, pdf_url, project_id
                ]
            else:
                query = """
                    UPDATE listed_work
                    SET title=%s, description=%s, estimated_price=%s, estimated_date=%s,
                        address=%s, state=%s, city=%s
                    WHERE work_id=%s
                """
                params = [
                    name, description, maxPrice, estimatedDate, 
                    address, state, city, project_id
                ]
            
            # Validate required fields
            if not all([name, description, maxPrice, estimatedDate]):
                return JsonResponse({"error": "Missing required fields"}, status=400)
            
            execute_query(query, params)
            ProjectActivity.objects.create(work_id=project_id, actor_user_id=user_id, actor_role="buyer", event_type="project_updated", detail="Project details updated")
            return JsonResponse({"message": "Project updated"}, status=200)
            
        except Exception as e:
            import traceback
            print("Error in update_project:", traceback.format_exc())
            return JsonResponse({"error": str(e)}, status=500)

# ----------------------------
# Completed Orders (completed_work)
# ----------------------------
def get_completed_orders(request):
    user_id = request.session.get("user_id")
    if not user_id:
        return JsonResponse({"error": "Unauthorized"}, status=401)

    query = """
        SELECT 
            cw.completed_work_id AS completedId,
            cw.price AS amount,
            cw.completion_date AS completionDate,
            cw.pdf_report AS report,
            cw.title AS projectName,
            cw.description AS projectDescription,
            cw.created_at AS workCreatedAt,

            -- Quotation details
            q.quotation_id AS quotationId,
            q.price AS quotationAmount,
            q.description AS quotationMessage,
            q.created_at AS quotationCreatedAt,

            -- Maker details
            maker.user_id AS makerId,
            maker.name AS makerName,
            maker.email AS makerEmail,

            -- Buyer details
            buyer.user_id AS buyerId,
            buyer.name AS buyerName,
            buyer.email AS buyerEmail

        FROM completed_work cw
        JOIN users maker ON cw.maker_id = maker.user_id
        JOIN users buyer ON cw.user_id = buyer.user_id
        LEFT JOIN quotation q ON cw.quotation_id = q.quotation_id
        WHERE cw.user_id = %s
    """

    orders = fetch_all(query, [user_id])
    return JsonResponse(orders, safe=False)

# ----------------------------
# ----------------------------
# Get Quotations for a Project
# ----------------------------
@csrf_exempt
def get_project_quotations(request, project_id):
    try:
        user_id = request.session.get("user_id")
        if not user_id:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        # Ensure project belongs to logged-in user
        query = "SELECT user_id FROM listed_work WHERE work_id = %s"
        result = fetch_all(query, [project_id])
        if not result or str(result[0]['user_id']) != str(user_id):
            return JsonResponse({"error": "Not authorized"}, status=403)

        # Fetch quotations with maker details
        query = """
        SELECT q.quotation_id, q.work_id, q.maker_id, q.description, 
               q.pdf_quotation, q.price, q.estimated_date, q.status, q.created_at,
               u.name AS maker_name, u.email AS maker_email, u.phone AS maker_phone,
               mcd.address AS maker_address
        FROM quotation q
        JOIN users u ON q.maker_id = u.user_id
        LEFT JOIN maker_company_details mcd ON q.maker_id = mcd.maker_id
        WHERE q.work_id = %s
        """
        quotations = fetch_all(query, [project_id])

        # Convert date fields & build URLs
        for q in quotations:
            if q["estimated_date"]:
                q["estimated_date"] = q["estimated_date"].isoformat()
            if q["created_at"]:
                q["created_at"] = q["created_at"].isoformat()
            if q["pdf_quotation"]:
                if not q["pdf_quotation"].startswith("http"):
                    # Only prepend domain for relative paths
                    q["pdf_quotation"] = request.build_absolute_uri(f"/media/{q['pdf_quotation']}")

        return JsonResponse(quotations, safe=False)

    except Exception as e:
        import traceback
        print("Error in get_project_quotations:", traceback.format_exc())
        return JsonResponse({"error": str(e)}, status=500)


@csrf_exempt
@require_http_methods(["GET"])
def project_activity(request, project_id):
    user_id = request.session.get("user_id")
    if not user_id:
        return JsonResponse({"error": "Unauthorized"}, status=401)
    project = fetch_all("SELECT user_id, title, created_at FROM listed_work WHERE work_id=%s", [project_id])
    if not project:
        return JsonResponse({"error": "Project not found."}, status=404)
    owner_id = project[0]["user_id"]
    role = fetch_all("SELECT role FROM users WHERE user_id=%s", [user_id])
    if str(owner_id) != str(user_id) and (not role or role[0]["role"] != "maker"):
        return JsonResponse({"error": "Not authorized"}, status=403)
    events = [{"event_type": "project_created", "detail": "Project posted", "created_at": project[0]["created_at"], "actor_role": "buyer"}]
    for item in ProjectActivity.objects.filter(work_id=project_id).values("event_type", "detail", "created_at", "actor_role"):
        if item["event_type"] not in {"project_created", "quotation_submitted"}:
            events.append(item)
    quotes = fetch_all("SELECT q.created_at, u.name AS maker_name FROM quotation q JOIN users u ON u.user_id=q.maker_id WHERE q.work_id=%s", [project_id])
    for quote in quotes:
        events.append({"event_type": "quotation_submitted", "detail": "Quotation submitted by " + str(quote["maker_name"] or "a maker"), "created_at": quote["created_at"], "actor_role": "maker"})
    for event in events:
        if event["created_at"]:
            event["created_at"] = event["created_at"].isoformat()
    events.sort(key=lambda item: item["created_at"] or "")
    return JsonResponse({"project": project[0]["title"], "events": events})


@csrf_exempt
@require_http_methods(["POST"])
def quotation_action(request, quotation_id):
    """Buyer actions for an open quotation: request negotiation or reject it."""
    try:
        user_id = request.session.get("user_id")
        if not user_id:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        try:
            action = json.loads(request.body or b"{}").get("action")
        except (json.JSONDecodeError, AttributeError):
            return JsonResponse({"error": "Invalid request body."}, status=400)
        if action not in {"negotiate", "reject"}:
            return JsonResponse({"error": "Choose negotiate or reject."}, status=400)

        rows = fetch_all(
            "SELECT q.work_id, lw.user_id FROM quotation q JOIN listed_work lw ON lw.work_id = q.work_id WHERE q.quotation_id = %s",
            [quotation_id],
        )
        if not rows:
            return JsonResponse({"error": "Quotation not found."}, status=404)
        if str(rows[0]["user_id"]) != str(user_id):
            return JsonResponse({"error": "You cannot update a quotation for another buyer's project."}, status=403)
        work_id = rows[0]["work_id"]
        with transaction.atomic():
            locked_project = fetch_all(
                "SELECT LOWER(COALESCE(status, 'active')) AS status FROM listed_work WHERE work_id = %s AND user_id = %s FOR UPDATE",
                [work_id, user_id],
            )
            if not locked_project or locked_project[0]["status"] != "active":
                return JsonResponse({"error": "This project is no longer open for quotation changes."}, status=409)
            locked_quote = fetch_all(
                "SELECT status FROM quotation WHERE quotation_id = %s AND work_id = %s FOR UPDATE",
                [quotation_id, work_id],
            )
            if not locked_quote:
                return JsonResponse({"error": "Quotation not found."}, status=404)
            current = (locked_quote[0]["status"] or "pending").lower()
            if action == "negotiate":
                if current not in {"pending", "counter_offer"}:
                    return JsonResponse({"error": "This quotation can no longer be negotiated."}, status=409)
                next_status = "negotiation_requested"
            else:
                if current not in {"pending", "counter_offer", "negotiation_requested"}:
                    return JsonResponse({"error": "This quotation can no longer be rejected."}, status=409)
                next_status = "rejected"
            execute_query("UPDATE quotation SET status = %s WHERE quotation_id = %s", [next_status, quotation_id])
            ProjectActivity.objects.create(work_id=work_id, actor_user_id=user_id, actor_role="buyer", event_type="quotation_" + next_status, detail=("Negotiation requested" if action == "negotiate" else "Quotation rejected"))
        return JsonResponse({"message": "Quotation updated.", "status": next_status})
    except Exception as e:
        print("Error in quotation_action:", e)
        return JsonResponse({"error": "Could not update the quotation. Please try again."}, status=500)


# ----------------------------
# Accept a Quotation
# ----------------------------
@csrf_exempt
def accept_quotation(request, quotation_id):
    try:
        user_id = request.session.get("user_id")
        if not user_id:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        # Get quotation + project details
        query = """
            SELECT q.quotation_id, q.work_id, q.maker_id, q.price, q.estimated_date, q.status AS quotation_status,
                   lw.user_id, lw.title, lw.description, lw.pdf_report
            FROM quotation q
            JOIN listed_work lw ON q.work_id = lw.work_id
            WHERE q.quotation_id = %s
        """
        result = fetch_all(query, [quotation_id])
        if not result:
            return JsonResponse({"error": "Quotation not found"}, status=404)

        q_data = result[0]
        work_id = q_data["work_id"]
        maker_id = q_data["maker_id"]
        price = q_data["price"]
        completion_date = q_data["estimated_date"]
        project_owner_id = q_data["user_id"]

        # Verify project ownership
        if str(project_owner_id) != str(user_id):
            return JsonResponse({"error": "Not authorized"}, status=403)
        # Serialize accepts for this project and commit the order/status changes together.
        with transaction.atomic():
            locked_project = fetch_all(
                "SELECT user_id, LOWER(COALESCE(status, 'active')) AS status FROM listed_work WHERE work_id = %s FOR UPDATE",
                [work_id],
            )
            if not locked_project or str(locked_project[0]["user_id"]) != str(user_id):
                return JsonResponse({"error": "Not authorized"}, status=403)
            if locked_project[0]["status"] != "active":
                return JsonResponse({"error": "This project is no longer open for acceptance."}, status=409)
            locked_quote = fetch_all(
                """SELECT q.status AS quotation_status, q.price, q.estimated_date,
                          lw.title, lw.description, lw.pdf_report
                   FROM quotation q JOIN listed_work lw ON lw.work_id = q.work_id
                   WHERE q.quotation_id = %s AND q.work_id = %s FOR UPDATE""",
                [quotation_id, work_id],
            )
            if not locked_quote or (locked_quote[0]["quotation_status"] or "pending").lower() not in {"pending", "counter_offer", "negotiation_requested"}:
                return JsonResponse({"error": "This quotation is no longer available to accept."}, status=409)
            if fetch_all("SELECT completed_work_id FROM completed_work WHERE quotation_id = %s", [quotation_id]):
                return JsonResponse({"error": "This quotation has already been accepted."}, status=409)

            q_data.update(locked_quote[0])
            price = q_data["price"]
            completion_date = q_data["estimated_date"]
            completion_date_str = completion_date.isoformat() if completion_date else None
            execute_query(
                """INSERT INTO completed_work
                   (user_id, maker_id, quotation_id, title, description, completion_date, price, pdf_report, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())""",
                [user_id, maker_id, quotation_id, q_data["title"], q_data["description"], completion_date_str, price, q_data["pdf_report"]],
            )
            execute_query("UPDATE listed_work SET status = 'Completed' WHERE work_id = %s", [work_id])
            execute_query("UPDATE quotation SET status = 'accepted' WHERE quotation_id = %s", [quotation_id])
            execute_query(
                "UPDATE quotation SET status = 'rejected' WHERE work_id = %s AND quotation_id != %s",
                [work_id, quotation_id],
            )
            ProjectActivity.objects.create(work_id=work_id, actor_user_id=user_id, actor_role="buyer", event_type="quotation_accepted", detail="Quotation accepted and order created")
        with connection.cursor() as cursor:
                cursor.execute(
                        "SELECT name, email,phone FROM users WHERE user_id=%s",
                        [user_id]
                    )
                result = cursor.fetchone()

                if result:
                    name, email,phone = result[0], result[1],result[2]
                    
                cursor.execute(
                        "SELECT plan FROM users WHERE user_id=%s",
                        [maker_id]
                    )
                result = cursor.fetchone()

                if result:
                    user_type = result[0]
                    
        with connection.cursor() as cursor:
                cursor.execute(
                        "SELECT name, email,phone FROM users WHERE user_id=%s",
                        [maker_id]
                    )
                result = cursor.fetchone()

                if result:
                    maker_name, maker_email,maker_phone = result[0], result[1],result[2]
                    
            
        subject = "A Customer Accepted Your Quotation"
        if user_type == "basic" or user_type == "pro":  # free or no plan
            var_email = "" 
            var_name = "Upgrade to Premium to get Buyer Details."
            var_phone = "Only Premium users get Direct contact to Buyer."
            message = f"""
Hi,

A customer has accepted your quotation on MachMate.
Since your plan does not provide you the Direct contact to the Buyer,
Please wait for Buyer to connect you.



Regards,
Team MachMate
            """
        else:  # premium
            var_name = f"Name : {name}"
            var_email = f"Email : {email}" 
            var_phone = f"Phone : {phone}"
            message = f"""
Hi,

A customer has accepted your quotation on MachMate.
Since you are a Premium user, you can contact them directly.

Customer Details:
Name: {name}
Email: {email}
Phone: {phone}

Reach out now and close the deal ✅

Regards,
Team MachMate
            """

        try:
            if maker_email:
                send_mail(subject, message, "machmate.contact@gmail.com", [maker_email], fail_silently=False)
        except Exception as e:
            print("Could not send quotation accepted email:", e)
        
        # To Machine Maker
        url = "https://api.msg91.com/api/v5/whatsapp/whatsapp-outbound-message/bulk/"

        headers = {
            "Content-Type": "application/json",
            "authkey": MSG91_AUTH_KEY
        }

        payload = {
            "integrated_number": INTEGRATED_NUMBER,
            "content_type": "template",
            "payload": {
                "messaging_product": "whatsapp",
                "type": "template",
                "template": {
                    "name": "quotation_accepted",
                    "language": {
                        "code": "en_US",
                        "policy": "deterministic"
                    },
                    "namespace": "7482ecae_8cc7_41ff_b279_6b574570c636",
                    "to_and_components": [
                        {
                            "to": [f"91{maker_phone}"],
                            "components": {
                                "body_1": {
                                    "type": "text",
                                    "value": maker_name
                                },
                                "body_2": {
                                    "type": "text",
                                    "value": q_data["title"]
                                },
                                "body_3": {
                                    "type": "text",
                                    "value": var_name
                                },
                                "body_4": {
                                    "type": "text",
                                    "value": var_phone
                                },
                                "body_5": {
                                    "type": "text",
                                    "value": var_email
                                }
                            }
                        }
                    ]
                }
            }
        }

        try:
            requests.post(url, json=payload, headers=headers, timeout=10)
        except requests.RequestException as e:
            print("Could not send maker quotation WhatsApp notification:", e)
        
        # TO Buyer
        url = "https://api.msg91.com/api/v5/whatsapp/whatsapp-outbound-message/bulk/"

        headers = {
            "Content-Type": "application/json",
            "authkey": MSG91_AUTH_KEY
        }

        payload = {
            "integrated_number": INTEGRATED_NUMBER,
            "content_type": "template",
            "payload": {
                "messaging_product": "whatsapp",
                "type": "template",
                "template": {
                    "name": "to_contact_machinemaker",
                    "language": {
                        "code": "en_US",
                        "policy": "deterministic"
                    },
                    "namespace": "7482ecae_8cc7_41ff_b279_6b574570c636",
                    "to_and_components": [
                        {
                            "to": [f"91{phone}"],
                            "components": {
                                "body_1": {
                                    "type": "text",
                                    "value": name
                                },
                                "body_2": {
                                    "type": "text",
                                    "value": maker_name
                                },
                                "body_3": {
                                    "type": "text",
                                    "value": maker_phone
                                },
                                "body_4": {
                                    "type": "text",
                                    "value": "Not Available"
                                }
                            }
                        }
                    ]
                }
            }
        }

        try:
            requests.post(url, json=payload, headers=headers, timeout=10)
        except requests.RequestException as e:
            print("Could not send buyer quotation WhatsApp notification:", e)
        return JsonResponse({"message": "Quotation accepted, project marked as completed"}, status=200)

    except Exception as e:
        import traceback
        print("Error in accept_quotation:", traceback.format_exc())
        return JsonResponse({"error": str(e)}, status=500)
# ----------------------------
# File Upload
# ----------------------------
import cloudinary.uploader # type: ignore
from rest_framework.response import Response
from rest_framework.decorators import api_view

@api_view(["POST"])
def upload_pdf(request):
    file = request.FILES.get("file")
    if not file:
        return Response({"error": "Choose a PDF file to upload."}, status=400)
    if file.size > 10 * 1024 * 1024:
        return Response({"error": "The PDF must be 10 MB or smaller."}, status=400)
    if file.content_type != "application/pdf":
        return Response({"error": "Only PDF files can be uploaded."}, status=400)
    try:
        result = cloudinary.uploader.upload(file, resource_type="raw")
        return Response({"url": result["secure_url"]})
    except Exception as e:
        print("PDF upload failed:", e)
        return Response({"error": "The PDF could not be uploaded. Please try again."}, status=502)

@csrf_exempt
@require_http_methods(["DELETE"])
def delete_project(request, project_id):
    try:
        user_id =request.session.get("user_id")  # current logged-in user ID
        if not user_id:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        with connection.cursor() as cursor:
            # ✅ Check if project exists and belongs to this buyer
            cursor.execute("""
                SELECT 1 
                FROM listed_work
                WHERE work_id = %s AND user_id = %s
                LIMIT 1
            """, [project_id, user_id])
            if not cursor.fetchone():
                return JsonResponse({"error": "Project not found"}, status=404)

            # ✅ Check if project has accepted quotations
            cursor.execute("""
                SELECT 1 FROM quotation 
                WHERE work_id = %s AND status = 'accepted'
                LIMIT 1
            """, [project_id])
            if cursor.fetchone():
                return JsonResponse(
                    {"error": "Cannot delete project with accepted quotations"},
                    status=400
                )

            # ✅ Delete quotations first (avoid orphan rows if no ON DELETE CASCADE)
            cursor.execute("""
                DELETE FROM quotation WHERE work_id = %s
            """, [project_id])

            # ✅ Delete the project (hard delete)
            cursor.execute("""
                DELETE FROM listed_work
                WHERE work_id = %s AND user_id = %s
            """, [project_id, user_id])

            if cursor.rowcount == 0:
                return JsonResponse({"error": "Project not found"}, status=404)

        return JsonResponse({"message": "Project deleted permanently"}, status=200)

    except Exception as e:
        import traceback
        print("DELETE ERROR:", traceback.format_exc())  # debug in console
        return JsonResponse({"error": str(e)}, status=500)
