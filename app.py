import os
from io import BytesIO
from functools import wraps
from xml.sax.saxutils import escape
from threading import Lock

from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, session, send_file, abort
)
from werkzeug.security import generate_password_hash, check_password_hash
from flask_socketio import SocketIO, join_room, leave_room, emit

from extensions import db
from ai.predict import predict_diabetes

from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle
)
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from datetime import datetime


# ================= APP CONFIGURATION =================

app = Flask(__name__)

app.secret_key = os.environ.get(
    "SECRET_KEY",
    "change-this-secret-key-before-deployment"
)

# ================= DATABASE CONFIGURATION =================

DATABASE_URL = os.environ.get("DATABASE_URL")

if DATABASE_URL:
    # Use Neon PostgreSQL in production
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace(
            "postgres://",
            "postgresql+psycopg://",
            1
        )
    elif DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = DATABASE_URL.replace(
            "postgresql://",
            "postgresql+psycopg://",
            1
        )

    app.config["SQLALCHEMY_DATABASE_URI"] = DATABASE_URL

else:
    # Use SQLite for local development
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///healthcare.db"

app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True
}

db.init_app(app)

# Socket.IO handles real-time signaling for WebRTC video calls.
# Threading mode avoids requiring eventlet/gevent for local development.
socketio = SocketIO(
    app,
    async_mode="threading",
    manage_session=True
)

# Tracks active participants in each consultation.
# This in-memory tracking is suitable for a single application process.
consultation_room_lock = Lock()

consultation_participants = {}
socket_consultation_map = {}

from model.models import (
    Patient,
    Prediction,
    Appointment,
    Doctor,
    Prescription,
    Consultation,
    EmotionRecord
)
# ================= DATABASE INITIALIZATION =================

with app.app_context():
    db.create_all()

# Admin credentials for local development.
# Set ADMIN_USERNAME and ADMIN_PASSWORD environment variables
# before deploying outside local development.
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "ChangeMe123!")


# ================= AUTHENTICATION HELPERS =================

def patient_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if not session.get("patient_email"):
            flash("Please log in as a patient first.")
            return redirect(url_for("login"))
        return function(*args, **kwargs)
    return wrapper


def doctor_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        doctor_email = session.get("doctor_email")

        if not doctor_email:
            flash("Please log in as a doctor first.")
            return redirect(url_for("doctor_login"))

        # Re-check approval on every protected doctor request.
        # This also blocks an already logged-in doctor if admin rejects them.
        doctor = Doctor.query.filter_by(email=doctor_email).first()

        if not doctor or doctor.status != "Approved":
            session.clear()
            flash("Your doctor account is not approved. Please contact the admin.")
            return redirect(url_for("doctor_login"))

        return function(*args, **kwargs)
    return wrapper


def admin_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if not session.get("admin_logged_in"):
            flash("Admin login required.")
            return redirect(url_for("admin_login"))
        return function(*args, **kwargs)
    return wrapper


def create_consultation(appointment):
    """Create one consultation room record for an approved appointment."""
    consultation = Consultation.query.filter_by(
        appointment_id=appointment.appointment_id
    ).first()

    if consultation is None:
        consultation = Consultation(
            appointment_id=appointment.appointment_id,
            status="Scheduled"
        )
        db.session.add(consultation)


def verify_password_and_upgrade(user, password):
    """
    Verify an existing hashed password.
    If the stored password is legacy plaintext, verify it once
    and upgrade it to a secure hash.
    """
    stored_password = user.password or ""

    if stored_password.startswith(("scrypt:", "pbkdf2:")):
        return check_password_hash(stored_password, password)

    if stored_password == password:
        user.password = generate_password_hash(password)
        db.session.commit()
        return True

    return False


# ================= HOME =================

@app.route("/")
def home():
    return render_template("index.html")


# ================= ABOUT =================

@app.route("/about")
def about():
    return render_template("about.html")


# ================= CONTACT =================

@app.route("/contact")
def contact():
    return render_template("contact.html")


# ================= REGISTRATION OPTIONS =================

@app.route("/register")
def register():
    return render_template("register.html")


# ================= PATIENT REGISTER =================

@app.route("/patient_register", methods=["GET", "POST"])
def patient_register():

    if request.method == "POST":

        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        age = request.form.get("age", "").strip()
        gender = request.form.get("gender", "").strip()
        address = request.form.get("address", "").strip()

        if not all([full_name, email, phone, password, age, gender, address]):
            flash("Please complete all required fields.")
            return render_template("patient_register.html")

        try:
            age_value = int(age)
            if not 1 <= age_value <= 120:
                raise ValueError
        except ValueError:
            flash("Please enter a valid age.")
            return render_template("patient_register.html")

        patient = Patient(
            full_name=full_name,
            email=email,
            phone=phone,
            password=generate_password_hash(password),
            age=age_value,
            gender=gender,
            address=address
        )

        try:
            db.session.add(patient)
            db.session.commit()
            flash("Patient registration successful!")
            return redirect(url_for("login"))

        except Exception:
            db.session.rollback()
            app.logger.exception("Patient registration failed")
            flash("Registration failed. This email may already be registered.")

    return render_template("patient_register.html")


# ================= DOCTOR REGISTER =================

@app.route("/doctor_register", methods=["GET", "POST"])
def doctor_register():

    if request.method == "POST":

        doctor_name = request.form.get("doctor_name", "").strip()
        specialization = request.form.get("specialization", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")

        if not all([doctor_name, specialization, email, phone, password]):
            flash("Please complete all required fields.")
            return render_template("doctor_register.html")

        doctor = Doctor(
            doctor_name=doctor_name,
            specialization=specialization,
            email=email,
            phone=phone,
            password=generate_password_hash(password),
            status="Pending"
        )

        try:
            db.session.add(doctor)
            db.session.commit()

            flash("Doctor registration successful! Please wait for admin approval.")
            return redirect(url_for("doctor_login"))

        except Exception:
            db.session.rollback()
            app.logger.exception("Doctor registration failed")
            flash("Registration failed. This email may already be registered.")

    return render_template("doctor_register.html")


# ================= PATIENT LOGIN =================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        patient = Patient.query.filter_by(email=email).first()

        if patient and verify_password_and_upgrade(patient, password):

            session.clear()
            session["patient_email"] = patient.email
            session["patient_name"] = patient.full_name

            flash("Login successful!")
            return redirect(url_for("patient_dashboard"))

        flash("Invalid email or password.")

    return render_template("login.html")


# ================= DOCTOR LOGIN =================

@app.route("/doctor_login", methods=["GET", "POST"])
def doctor_login():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        doctor = Doctor.query.filter_by(email=email).first()

        if doctor and verify_password_and_upgrade(doctor, password):

            if doctor.status == "Pending":
                flash("Your account is waiting for admin approval.")
                return redirect(url_for("doctor_login"))

            if doctor.status == "Rejected":
                flash("Your doctor registration has been rejected. Please contact the admin.")
                return redirect(url_for("doctor_login"))

            if doctor.status != "Approved":
                flash("Your account is not approved. Please contact the admin.")
                return redirect(url_for("doctor_login"))

            session.clear()
            session["doctor_email"] = doctor.email
            session["doctor_name"] = doctor.doctor_name

            flash("Doctor login successful!")
            return redirect(url_for("doctor_dashboard"))

        flash("Invalid doctor email or password.")

    return render_template("doctor_login.html")


# ================= ADMIN LOGIN =================

@app.route("/admin_login", methods=["GET", "POST"])
def admin_login():

    if request.method == "POST":

        username = request.form.get("username", "")
        password = request.form.get("password", "")

        if (
            username == ADMIN_USERNAME
            and password == ADMIN_PASSWORD
        ):
            session.clear()
            session["admin_logged_in"] = True
            session["admin_username"] = username

            flash("Admin login successful!")
            return redirect(url_for("admin_dashboard"))

        flash("Invalid admin username or password.")

    return render_template("admin_login.html")


# ================= PATIENT DASHBOARD =================

@app.route("/patient_dashboard")
@patient_required
def patient_dashboard():
    return render_template("patient_dashboard.html")


# ================= DOCTOR DASHBOARD =================

@app.route("/doctor_dashboard")
@doctor_required
def doctor_dashboard():

    appointments = Appointment.query.filter_by(
        doctor_name=session["doctor_name"]
    ).order_by(
        Appointment.appointment_date.asc()
    ).all()

    return render_template(
        "doctor_dashboard.html",
        appointments=appointments
    )

@app.route("/doctor/view_patient/<int:id>")
@doctor_required
def doctor_view_patient(id):

    appointment = Appointment.query.get_or_404(id)

    # Ensure doctor can access only their own appointments
    if appointment.doctor_name != session["doctor_name"]:
        abort(403)

    # Find patient using appointment email
    patient = Patient.query.filter_by(
        email=appointment.patient_email
    ).first_or_404()

    return render_template(
        "doctor_view_patient.html",
        patient=patient,
        appointment=appointment
    )
@app.route("/doctor/patient_history/<int:id>")
@doctor_required
def doctor_patient_history(id):

    # Get appointment
    appointment = Appointment.query.get_or_404(id)

    # Security check: doctor can access only their own appointments
    if appointment.doctor_name != session["doctor_name"]:
        abort(403)

    # Get patient
    patient = Patient.query.filter_by(
        email=appointment.patient_email
    ).first_or_404()

    # Get previous AI predictions
    predictions = Prediction.query.filter_by(
        patient_email=patient.email
    ).order_by(
        Prediction.prediction_date.desc()
    ).all()

    # Get previous prescriptions
    prescriptions = Prescription.query.filter_by(
        patient_email=patient.email
    ).order_by(
        Prescription.prescription_date.desc()
    ).all()

    return render_template(
        "doctor_patient_history.html",
        patient=patient,
        appointment=appointment,
        predictions=predictions,
        prescriptions=prescriptions
    )
# ================= APPROVE APPOINTMENT =================

@app.route("/approve/<int:id>", methods=["POST"])
@doctor_required
def approve_appointment(id):

    appointment = Appointment.query.get_or_404(id)

    if appointment.doctor_name != session["doctor_name"]:
        abort(403)

    if appointment.status != "Pending":
        flash("Only pending appointments can be approved.", "warning")
        return redirect(url_for("doctor_dashboard"))

    appointment.status = "Approved"
    create_consultation(appointment)
    db.session.commit()

    flash("Appointment approved successfully! A consultation room has been scheduled.")
    return redirect(url_for("doctor_dashboard"))

# ================= DOCTOR REJECT APPOINTMENT =================

@app.route("/doctor/reject_appointment/<int:id>", methods=["POST"])
@doctor_required
def doctor_reject_appointment(id):

    appointment = Appointment.query.get_or_404(id)

    # Verify appointment belongs to logged-in doctor
    if appointment.doctor_name != session["doctor_name"]:
        abort(403)

    if appointment.status != "Pending":
        flash("Only pending appointments can be rejected.", "warning")
        return redirect(url_for("doctor_dashboard"))

    appointment.status = "Rejected"

    db.session.commit()

    flash("Appointment rejected successfully!", "success")

    return redirect(url_for("doctor_dashboard"))


# ================= ADMIN DASHBOARD =================

@app.route("/admin_dashboard")
@admin_required
def admin_dashboard():
    total_patients = Patient.query.count()
    total_doctors = Doctor.query.count()
    total_appointments = Appointment.query.count()
    total_predictions = Prediction.query.count()
    total_prescriptions = Prescription.query.count()

    pending_doctors = Doctor.query.filter_by(
        status="Pending"
    ).order_by(Doctor.doctor_id.desc()).all()

    all_doctors = Doctor.query.order_by(
        Doctor.doctor_id.desc()
    ).all()

    rejected_doctors = Doctor.query.filter_by(
        status="Rejected"
    ).order_by(Doctor.doctor_id.desc()).all()

    return render_template(
        "admin_dashboard.html",
        total_patients=total_patients,
        total_doctors=total_doctors,
        total_appointments=total_appointments,
        total_predictions=total_predictions,
        total_prescriptions=total_prescriptions,
        pending_doctors=pending_doctors,
        all_doctors=all_doctors,
        rejected_doctors=rejected_doctors
    )
# ================= APPROVE DOCTOR =================

@app.route("/admin/approve_doctor/<int:id>", methods=["POST"])
@admin_required
def approve_doctor(id):

    doctor = Doctor.query.get_or_404(id)
    doctor.status = "Approved"
    db.session.commit()

    flash("Doctor approved successfully!")
    return redirect(url_for("admin_dashboard"))


# ================= REJECT DOCTOR =================

@app.route("/admin/reject_doctor/<int:id>", methods=["POST"])
@admin_required
def reject_doctor(id):

    doctor = Doctor.query.get_or_404(id)
    doctor.status = "Rejected"
    db.session.commit()

    flash("Doctor registration rejected.")
    return redirect(url_for("admin_dashboard"))


# ================= AI DIABETES PREDICTION =================

@app.route("/predict", methods=["GET", "POST"])
@patient_required
def predict():

    prediction = None

    if request.method == "POST":

        try:
            field_names = [
                "pregnancies",
                "glucose",
                "bloodpressure",
                "skinthickness",
                "insulin",
                "bmi",
                "dpf",
                "age"
            ]

            values = [
                float(request.form[name])
                for name in field_names
            ]

            if not all(
                value >= 0 and value < float("inf")
                for value in values
            ):
                raise ValueError

            if not 1 <= values[7] <= 120:
                raise ValueError

            prediction = predict_diabetes(values)

            new_prediction = Prediction(
                patient_email=session["patient_email"],
                disease="Diabetes",
                result=prediction
            )

            db.session.add(new_prediction)
            db.session.commit()

        except (ValueError, TypeError, KeyError):
            db.session.rollback()
            flash("Please enter valid numeric values.")
        except Exception:
            db.session.rollback()
            app.logger.exception("Diabetes prediction failed")
            flash("Prediction could not be completed.")

    return render_template(
        "predict.html",
        prediction=prediction
    )


# ================= MEDICAL HISTORY =================

@app.route("/medical_history")
@patient_required
def medical_history():

    predictions = Prediction.query.filter_by(
        patient_email=session["patient_email"]
    ).order_by(
        Prediction.prediction_date.desc()
    ).all()

    return render_template(
        "medical_history.html",
        predictions=predictions
    )


# ================= BOOK APPOINTMENT =================

@app.route("/book_appointment", methods=["GET", "POST"])
@patient_required
def book_appointment():

    if request.method == "POST":

        doctor_name = request.form.get("doctor_name", "").strip()
        appointment_date = request.form.get("appointment_date", "").strip()
        appointment_time = request.form.get("appointment_time", "").strip()
        reason = request.form.get("reason", "").strip()

        doctor = Doctor.query.filter_by(
            doctor_name=doctor_name,
            status="Approved"
        ).first()

        if not doctor or not appointment_date or not appointment_time:
            flash("Please select an approved doctor and provide a valid date and time.")
            return redirect(url_for("book_appointment"))

        appointment = Appointment(
            patient_email=session["patient_email"],
            doctor_name=doctor.doctor_name,
            appointment_date=appointment_date,
            appointment_time=appointment_time,
            reason=reason
        )

        db.session.add(appointment)
        db.session.commit()

        flash("Appointment booked successfully!")
        return redirect(url_for("my_appointments"))

    doctors = Doctor.query.filter_by(status="Approved").all()

    return render_template(
        "book_appointment.html",
        doctors=doctors
    )


# ================= MY APPOINTMENTS =================

@app.route("/my_appointments")
@patient_required
def my_appointments():

    appointments = Appointment.query.filter_by(
        patient_email=session["patient_email"]
    ).order_by(
        Appointment.appointment_id.desc()
    ).all()

    return render_template(
        "my_appointments.html",
        appointments=appointments
    )

# ================= SECURE VIDEO CONSULTATION ROOM =================

@app.route("/consultation/<int:appointment_id>")
def consultation_room(appointment_id):

    patient_email = session.get("patient_email")
    doctor_email = session.get("doctor_email")

    if not patient_email and not doctor_email:
        flash("Please log in to access the consultation.")
        return redirect(url_for("login"))

    appointment = Appointment.query.get_or_404(appointment_id)

    is_patient = False

    # Verify patient access
    if patient_email:

        if appointment.patient_email != patient_email:
            abort(403)

        is_patient = True

    # Verify doctor access
    elif doctor_email:

        doctor = Doctor.query.filter_by(
            email=doctor_email
        ).first()

        if not doctor or doctor.status != "Approved":
            session.clear()
            flash("Your doctor account is not approved.")
            return redirect(url_for("doctor_login"))

        if appointment.doctor_name != doctor.doctor_name:
            abort(403)

    # Only approved appointments can enter the room
    if appointment.status != "Approved":
        flash("The consultation is available only for approved appointments.")
        return redirect(
            url_for("my_appointments")
            if is_patient
            else url_for("doctor_dashboard")
        )

    # Find or create consultation record
    consultation = Consultation.query.filter_by(
        appointment_id=appointment.appointment_id
    ).first()

    if not consultation:

        consultation = Consultation(
            appointment_id=appointment.appointment_id,
            status="Scheduled"
        )

        db.session.add(consultation)
        db.session.commit()

    return render_template(
        "consultation_room.html",
        appointment=appointment,
        consultation=consultation,
        is_patient=is_patient
    )


# ================= PATIENT EMOTION ANALYSIS CONSENT =================

@app.route(
    "/consultation/<int:appointment_id>/emotion-consent",
    methods=["POST"]
)
@patient_required
def consultation_consent(appointment_id):

    appointment = Appointment.query.get_or_404(appointment_id)

    # Verify appointment ownership
    if appointment.patient_email != session["patient_email"]:
        abort(403)

    if appointment.status != "Approved":
        flash("Consent can only be updated for approved appointments.")
        return redirect(url_for("my_appointments"))

    consultation = Consultation.query.filter_by(
        appointment_id=appointment.appointment_id
    ).first()

    if not consultation:

        consultation = Consultation(
            appointment_id=appointment.appointment_id,
            status="Scheduled"
        )

        db.session.add(consultation)

    consent = request.form.get("emotion_consent") == "yes"

    consultation.emotion_consent = consent

    consultation.consent_given_at = (
        datetime.utcnow() if consent else None
    )

    db.session.commit()

    if consent:
        flash("Facial-expression analysis consent enabled.", "success")
    else:
        flash("Facial-expression analysis consent declined or withdrawn.", "info")

    return redirect(
        url_for(
            "consultation_room",
            appointment_id=appointment.appointment_id
        )
    )


# ================= PATIENT CANCEL APPOINTMENT =================

@app.route("/cancel_my_appointment/<int:id>", methods=["POST"])
@patient_required
def cancel_my_appointment(id):

    appointment = Appointment.query.get_or_404(id)

    # Ensure the appointment belongs to the logged-in patient
    if appointment.patient_email != session["patient_email"]:
        abort(403)

    # Patients can cancel only pending appointments
    if appointment.status != "Pending":
        flash("Only pending appointments can be cancelled.", "warning")
        return redirect(url_for("my_appointments"))

    appointment.status = "Cancelled"

    db.session.commit()

    flash("Appointment cancelled successfully!", "success")

    return redirect(url_for("my_appointments"))

# ================= WRITE PRESCRIPTION =================

@app.route("/write_prescription/<int:id>", methods=["GET", "POST"])
@doctor_required
def write_prescription(id):

    appointment = Appointment.query.get_or_404(id)

    if appointment.doctor_name != session["doctor_name"]:
        abort(403)

    if request.method == "POST":

        disease = request.form.get("disease", "").strip()
        medicines = request.form.get("medicines", "").strip()
        notes = request.form.get("notes", "").strip()

        if not disease or not medicines:
            flash("Disease and medicines are required.")
            return redirect(url_for("write_prescription", id=id))

        prescription = Prescription(
            patient_email=appointment.patient_email,
            doctor_name=session["doctor_name"],
            disease=disease,
            medicines=medicines,
            notes=notes
        )

        db.session.add(prescription)
        db.session.commit()

        flash("Prescription saved successfully!")
        return redirect(url_for("doctor_dashboard"))

    return render_template(
        "write_prescription.html",
        appointment=appointment
    )


# ================= PATIENT PRESCRIPTIONS =================

@app.route("/patient_prescriptions")
@patient_required
def patient_prescriptions():

    prescriptions = Prescription.query.filter_by(
        patient_email=session["patient_email"]
    ).order_by(
        Prescription.prescription_date.desc()
    ).all()

    return render_template(
        "patient_prescriptions.html",
        prescriptions=prescriptions
    )


# ================= ALL PATIENTS =================


@app.route("/all_patients")
@admin_required
def all_patients():

    search = request.args.get("search", "").strip()

    query = Patient.query

    if search:
        query = query.filter(
            db.or_(
                Patient.full_name.ilike(f"%{search}%"),
                Patient.email.ilike(f"%{search}%")
            )
        )

    patients = query.order_by(Patient.patient_id.desc()).all()

    return render_template(
        "all_patients.html",
        patients=patients,
        search=search
    )

@app.route("/view_patient/<int:id>")
@admin_required
def view_patient(id):

    patient = Patient.query.get_or_404(id)

    return render_template(
        "view_patient.html",
        patient=patient
    )

@app.route("/delete_patient/<int:id>", methods=["POST"])
@admin_required
def delete_patient(id):

    patient = Patient.query.get_or_404(id)

    try:
        db.session.delete(patient)
        db.session.commit()

        flash("Patient deleted successfully!", "success")

    except Exception as e:
        db.session.rollback()
        flash("Unable to delete patient. Related records may exist.", "danger")

    return redirect(url_for("all_patients"))



# ================= ALL DOCTORS =================

@app.route("/all_doctors")
@admin_required
def all_doctors():

    doctors = Doctor.query.filter_by(
        status="Approved"
    ).all()

    return render_template(
        "all_doctors.html",
        doctors=doctors
    )

# ================= ALL APPOINTMENTS =================

@app.route("/all_appointments")
@admin_required
def all_appointments():

    search = request.args.get("search", "").strip()
    selected_status = request.args.get("status", "").strip()

    query = Appointment.query

    # Search by patient email or doctor name
    if search:
        query = query.filter(
            db.or_(
                Appointment.patient_email.ilike(f"%{search}%"),
                Appointment.doctor_name.ilike(f"%{search}%")
            )
        )

    # Filter by appointment status
    if selected_status:
        query = query.filter_by(status=selected_status)

    appointments = query.order_by(
        Appointment.appointment_id.desc()
    ).all()

    return render_template(
        "all_appointments.html",
        appointments=appointments,
        search=search,
        selected_status=selected_status
    )

@app.route(
    "/admin/approve_appointment/<int:id>",
    methods=["POST"],
    endpoint="admin_approve_appointment"
)
@admin_required
def admin_approve_appointment(id):

    appointment = Appointment.query.get_or_404(id)

    if appointment.status != "Pending":
        flash("Only pending appointments can be approved.", "warning")
        return redirect(url_for("all_appointments"))

    appointment.status = "Approved"
    create_consultation(appointment)
    db.session.commit()

    flash("Appointment approved successfully! A consultation room has been scheduled.", "success")

    return redirect(url_for("all_appointments"))


@app.route("/admin/reject_appointment/<int:id>", methods=["POST"])
@admin_required
def reject_appointment(id):

    appointment = Appointment.query.get_or_404(id)

    if appointment.status != "Pending":
        flash("Only pending appointments can be rejected.", "warning")
        return redirect(url_for("all_appointments"))

    appointment.status = "Rejected"
    db.session.commit()

    flash("Appointment rejected successfully!", "success")

    return redirect(url_for("all_appointments"))


@app.route("/admin/cancel_appointment/<int:id>", methods=["POST"])
@admin_required
def cancel_appointment(id):

    appointment = Appointment.query.get_or_404(id)

    if appointment.status != "Approved":
        flash("Only approved appointments can be cancelled.", "warning")
        return redirect(url_for("all_appointments"))

    appointment.status = "Cancelled"
    db.session.commit()

    flash("Appointment cancelled successfully!", "success")

    return redirect(url_for("all_appointments"))

# ================= ALL PRESCRIPTIONS =================

@app.route("/all_prescriptions")
@admin_required
def all_prescriptions():

    prescriptions = Prescription.query.all()

    return render_template(
        "all_prescriptions.html",
        prescriptions=prescriptions
    )


# ================= PATIENT PROFILE =================

@app.route("/profile")
@patient_required
def profile():

    patient = Patient.query.filter_by(
        email=session["patient_email"]
    ).first_or_404()

    return render_template(
        "profile.html",
        patient=patient
    )


# ================= EDIT PROFILE =================

@app.route("/edit_profile", methods=["GET", "POST"])
@patient_required
def edit_profile():

    patient = Patient.query.filter_by(
        email=session["patient_email"]
    ).first_or_404()

    if request.method == "POST":

        patient.full_name = request.form.get("full_name", "").strip()
        patient.phone = request.form.get("phone", "").strip()
        patient.gender = request.form.get("gender", "").strip()
        patient.address = request.form.get("address", "").strip()

        try:
            age_value = request.form.get("age", "").strip()
            patient.age = int(age_value) if age_value else None

            if patient.age is not None and not 1 <= patient.age <= 120:
                raise ValueError

        except ValueError:
            flash("Please enter a valid age.")
            return redirect(url_for("edit_profile"))

        db.session.commit()

        session["patient_name"] = patient.full_name

        flash("Profile updated successfully!")
        return redirect(url_for("profile"))

    return render_template(
        "edit_profile.html",
        patient=patient
    )


# ================= DOWNLOAD COMPLETE MEDICAL REPORT PDF =================

@app.route("/download_medical_report")
@patient_required
def download_medical_report():

    # Get logged-in patient
    patient = Patient.query.filter_by(
        email=session["patient_email"]
    ).first_or_404()

    # Get patient's AI prediction history
    predictions = Prediction.query.filter_by(
        patient_email=patient.email
    ).order_by(
        Prediction.prediction_date.desc()
    ).all()

    # Get patient's prescription history
    prescriptions = Prescription.query.filter_by(
        patient_email=patient.email
    ).order_by(
        Prescription.prescription_date.desc()
    ).all()

    buffer = BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=35,
        leftMargin=35,
        topMargin=40,
        bottomMargin=40
    )

    styles = getSampleStyleSheet()

    story = []

    # Helper to safely format text in PDF tables
    def make_paragraph(value):
        value = escape(
            str(value) if value is not None else "Not provided"
        ).replace("\n", "<br/>")

        return Paragraph(value, styles["BodyText"])

    # PDF heading
    story.append(
        Paragraph("AI Healthcare System", styles["Title"])
    )

    story.append(
        Paragraph("Complete Patient Medical Report", styles["Heading2"])
    )

    story.append(Spacer(1, 20))

    # Patient details
    story.append(
        Paragraph("1. Patient Information", styles["Heading2"])
    )

    patient_data = [
        ["Patient Name", make_paragraph(patient.full_name)],
        ["Patient ID", make_paragraph(patient.patient_id)],
        ["Email", make_paragraph(patient.email)],
        ["Phone", make_paragraph(patient.phone)],
        ["Age", make_paragraph(patient.age)],
        ["Gender", make_paragraph(patient.gender)],
        ["Address", make_paragraph(patient.address)]
    ]

    patient_table = Table(
        patient_data,
        colWidths=[120, 390]
    )

    patient_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.lightblue),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("PADDING", (0, 0), (-1, -1), 8)
    ]))

    story.append(patient_table)
    story.append(Spacer(1, 20))

    # AI prediction history
    story.append(
        Paragraph("2. AI Diabetes Prediction History", styles["Heading2"])
    )

    prediction_data = [[
        "ID",
        "Disease",
        "Result",
        "Prediction Date"
    ]]

    for prediction in predictions:

        prediction_date = (
            prediction.prediction_date.strftime("%d-%m-%Y %I:%M %p")
            if prediction.prediction_date
            else "Not available"
        )

        prediction_data.append([
            make_paragraph(prediction.prediction_id),
            make_paragraph(prediction.disease),
            make_paragraph(prediction.result),
            make_paragraph(prediction_date)
        ])

    if not predictions:
        prediction_data.append([
            make_paragraph("-"),
            make_paragraph("-"),
            make_paragraph("No prediction records found"),
            make_paragraph("-")
        ])

    prediction_table = Table(
        prediction_data,
        colWidths=[45, 95, 200, 170],
        repeatRows=1
    )

    prediction_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.lightblue),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("PADDING", (0, 0), (-1, -1), 7)
    ]))

    story.append(prediction_table)
    story.append(Spacer(1, 20))

    # Prescription history
    story.append(
        Paragraph("3. Prescription History", styles["Heading2"])
    )

    prescription_data = [[
        "ID",
        "Doctor",
        "Disease",
        "Medicines",
        "Date"
    ]]

    for prescription in prescriptions:

        prescription_date = (
            prescription.prescription_date.strftime("%d-%m-%Y %I:%M %p")
            if prescription.prescription_date
            else "Not available"
        )

        prescription_data.append([
            make_paragraph(prescription.prescription_id),
            make_paragraph(prescription.doctor_name),
            make_paragraph(prescription.disease),
            make_paragraph(
                (prescription.medicines or "")
                + "\nNotes: "
                + (prescription.notes or "No notes")
            ),
            make_paragraph(prescription_date)
        ])

    if not prescriptions:
        prescription_data.append([
            make_paragraph("-"),
            make_paragraph("-"),
            make_paragraph("-"),
            make_paragraph("No prescription records found"),
            make_paragraph("-")
        ])

    prescription_table = Table(
        prescription_data,
        colWidths=[35, 90, 85, 200, 100],
        repeatRows=1
    )

    prescription_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.lightgreen),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("PADDING", (0, 0), (-1, -1), 7)
    ]))

    story.append(prescription_table)

    # Medical information disclaimer
    story.append(Spacer(1, 25))

    story.append(
        Paragraph(
            "<b>Disclaimer:</b> AI prediction results are for "
            "informational and decision-support purposes only. "
            "They are not confirmed medical diagnoses. "
            "Consult a qualified healthcare professional.",
            styles["Italic"]
        )
    )

    # Generate PDF
    doc.build(story)

    buffer.seek(0)

    return send_file(
        buffer,
        as_attachment=True,
        download_name="patient_medical_report.pdf",
        mimetype="application/pdf"
    )

# ================= DOWNLOAD PRESCRIPTION PDF =================

@app.route("/download_prescription/<int:id>")
@patient_required
def download_prescription(id):

    prescription = Prescription.query.get_or_404(id)

    if prescription.patient_email != session["patient_email"]:
        abort(403)

    buffer = BytesIO()

    doc = SimpleDocTemplate(buffer)
    styles = getSampleStyleSheet()

    story = [
        Paragraph("AI Healthcare System", styles["Title"]),
        Spacer(1, 20),
        Paragraph(
            "<b>Patient Email:</b> " + escape(prescription.patient_email),
            styles["Normal"]
        ),
        Paragraph(
            "<b>Doctor:</b> " + escape(prescription.doctor_name),
            styles["Normal"]
        ),
        Paragraph(
            "<b>Disease:</b> " + escape(prescription.disease or ""),
            styles["Normal"]
        ),
        Paragraph(
            "<b>Medicines:</b> " + escape(prescription.medicines or ""),
            styles["Normal"]
        ),
        Paragraph(
            "<b>Notes:</b> " + escape(prescription.notes or ""),
            styles["Normal"]
        )
    ]

    if prescription.prescription_date:
        story.append(
            Paragraph(
                "<b>Date:</b> " + prescription.prescription_date.strftime(
                    "%d-%m-%Y %H:%M"
                ),
                styles["Normal"]
            )
        )

    doc.build(story)
    buffer.seek(0)

    return send_file(
        buffer,
        as_attachment=True,
        download_name=f"prescription_{id}.pdf",
        mimetype="application/pdf"
    )


# ================= LOGOUT =================

@app.route("/logout")
def logout():

    session.clear()

    flash("Logged out successfully!")
    return redirect(url_for("home"))

# ================= VIDEO CONSULTATION SOCKET SIGNALING =================

def get_authorized_consultation(appointment_id):
    """
    Return an approved appointment only for its assigned patient
    or approved doctor.
    """

    appointment = db.session.get(Appointment, appointment_id)

    if not appointment or appointment.status != "Approved":
        return None

    patient_email = session.get("patient_email")
    doctor_email = session.get("doctor_email")

    # Patient authorization
    if patient_email:
        if appointment.patient_email == patient_email:
            return appointment

    # Doctor authorization
    if doctor_email:
        doctor = Doctor.query.filter_by(
            email=doctor_email
        ).first()

        if (
            doctor
            and doctor.status == "Approved"
            and appointment.doctor_name == doctor.doctor_name
        ):
            return appointment

    return None


def is_socket_participant(appointment_id):
    """Check whether this socket has joined this consultation."""

    return (
        socket_consultation_map.get(request.sid) == appointment_id
    )


def remove_socket_from_consultation(sid, notify=True):
    """Remove a socket from its consultation and notify the other participant."""

    with consultation_room_lock:

        appointment_id = socket_consultation_map.pop(sid, None)

        if appointment_id is None:
            return

        participants = consultation_participants.get(
            appointment_id,
            set()
        )

        participants.discard(sid)

        if not participants:
            consultation_participants.pop(
                appointment_id,
                None
            )

        else:
            consultation_participants[appointment_id] = participants

    if notify:
        socketio.emit(
            "participant_left",
            {"appointment_id": appointment_id},
            to=f"consultation-{appointment_id}",
            skip_sid=sid
        )

    # The socket leaves its signaling room.
    leave_room(f"consultation-{appointment_id}", sid=sid)


@socketio.on("join_consultation")
def socket_join_consultation(data):

    """Authorize a participant and add them to a consultation room."""

    try:
        appointment_id = int(
            (data or {}).get("appointment_id")
        )

    except (TypeError, ValueError):
        emit(
            "consultation_error",
            {"message": "Invalid appointment ID."}
        )
        return

    appointment = get_authorized_consultation(
        appointment_id
    )

    if appointment is None:
        emit(
            "consultation_error",
            {
                "message":
                "You are not authorized to join this consultation."
            }
        )
        return

    sid = request.sid
    room = f"consultation-{appointment_id}"

    with consultation_room_lock:

        # Prevent one socket from joining multiple consultation rooms.
        existing_appointment = socket_consultation_map.get(sid)

        if existing_appointment is not None:

            if existing_appointment == appointment_id:
                emit(
                    "consultation_joined",
                    {
                        "appointment_id": appointment_id,
                        "message": "Already connected to this consultation."
                    }
                )
                return

            emit(
                "consultation_error",
                {
                    "message":
                    "You are already connected to another consultation."
                }
            )
            return

        participants = consultation_participants.setdefault(
            appointment_id,
            set()
        )

        # Only one patient and one doctor should join.
        if len(participants) >= 2:

            emit(
                "consultation_error",
                {
                    "message":
                    "This consultation already has two participants."
                }
            )

            return

        participants.add(sid)

        socket_consultation_map[sid] = appointment_id

        participant_count = len(participants)

    join_room(room)

    emit(
        "consultation_joined",
        {
            "appointment_id": appointment_id,
            "message": "Connected to the consultation signaling room.",
            "participant_count": participant_count
        }
    )

    # Important:
    # Only the participant who was already in the room receives
    # participant_joined. The newly joined participant does not.
    #
    # This makes the existing participant the initial offer creator.
    if participant_count == 2:

        emit(
            "participant_joined",
            {
                "appointment_id": appointment_id
            },
            to=room,
            skip_sid=sid
        )


@socketio.on("webrtc_offer")
def socket_webrtc_offer(data):

    """Relay a valid WebRTC offer to the other authorized participant."""

    data = data or {}

    try:
        appointment_id = int(data.get("appointment_id"))

    except (TypeError, ValueError):
        emit(
            "consultation_error",
            {"message": "Invalid appointment ID."}
        )
        return

    if get_authorized_consultation(appointment_id) is None:
        emit(
            "consultation_error",
            {"message": "You are not authorized for this consultation."}
        )
        return

    if not is_socket_participant(appointment_id):
        emit(
            "consultation_error",
            {"message": "Join the consultation before sending an offer."}
        )
        return

    offer = data.get("offer")

    if (
        not isinstance(offer, dict)
        or offer.get("type") != "offer"
        or not isinstance(offer.get("sdp"), str)
        or len(offer.get("sdp")) > 200000
    ):
        emit(
            "consultation_error",
            {"message": "Invalid WebRTC offer."}
        )
        return

    emit(
        "webrtc_offer",
        {"offer": offer},
        to=f"consultation-{appointment_id}",
        skip_sid=request.sid
    )


@socketio.on("webrtc_answer")
def socket_webrtc_answer(data):

    """Relay a valid WebRTC answer to the other authorized participant."""

    data = data or {}

    try:
        appointment_id = int(data.get("appointment_id"))

    except (TypeError, ValueError):
        emit(
            "consultation_error",
            {"message": "Invalid appointment ID."}
        )
        return

    if get_authorized_consultation(appointment_id) is None:
        emit(
            "consultation_error",
            {"message": "You are not authorized for this consultation."}
        )
        return

    if not is_socket_participant(appointment_id):
        emit(
            "consultation_error",
            {"message": "Join the consultation before sending an answer."}
        )
        return

    answer = data.get("answer")

    if (
        not isinstance(answer, dict)
        or answer.get("type") != "answer"
        or not isinstance(answer.get("sdp"), str)
        or len(answer.get("sdp")) > 200000
    ):
        emit(
            "consultation_error",
            {"message": "Invalid WebRTC answer."}
        )
        return

    emit(
        "webrtc_answer",
        {"answer": answer},
        to=f"consultation-{appointment_id}",
        skip_sid=request.sid
    )


@socketio.on("webrtc_ice_candidate")
def socket_webrtc_ice_candidate(data):

    """Relay valid ICE candidates between authorized participants."""

    data = data or {}

    try:
        appointment_id = int(data.get("appointment_id"))

    except (TypeError, ValueError):
        emit(
            "consultation_error",
            {"message": "Invalid appointment ID."}
        )
        return

    if get_authorized_consultation(appointment_id) is None:
        emit(
            "consultation_error",
            {"message": "You are not authorized for this consultation."}
        )
        return

    if not is_socket_participant(appointment_id):
        emit(
            "consultation_error",
            {"message": "Join the consultation before sending ICE candidates."}
        )
        return

    candidate = data.get("candidate")

    if (
        not isinstance(candidate, dict)
        or not isinstance(candidate.get("candidate"), str)
        or len(candidate.get("candidate")) > 10000
    ):
        emit(
            "consultation_error",
            {"message": "Invalid ICE candidate."}
        )
        return

    emit(
        "webrtc_ice_candidate",
        {"candidate": candidate},
        to=f"consultation-{appointment_id}",
        skip_sid=request.sid
    )


@socketio.on("leave_consultation")
def socket_leave_consultation(data):

    """Allow a participant to leave the consultation."""

    try:
        appointment_id = int(
            (data or {}).get("appointment_id")
        )

    except (TypeError, ValueError):
        return

    if not is_socket_participant(appointment_id):
        return

    remove_socket_from_consultation(
        request.sid,
        notify=True
    )


@socketio.on("disconnect")
def socket_disconnect():

    """Clean up consultation membership when a browser disconnects."""

    remove_socket_from_consultation(
        request.sid,
        notify=True
    )


# ================= END VIDEO CONSULTATION SOCKET SIGNALING =================


# ================= MAIN =================

if __name__ == "__main__":

    with app.app_context():
        db.create_all()

    socketio.run(app, debug=True, allow_unsafe_werkzeug=True)
