
from extensions import db
from datetime import datetime
import uuid


# -------------------- PATIENT TABLE --------------------

class Patient(db.Model):

    __tablename__ = "patient"

    patient_id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False)
    phone = db.Column(db.String(15))
    password = db.Column(db.String(255), nullable=False)
    age = db.Column(db.Integer)
    gender = db.Column(db.String(10))
    address = db.Column(db.Text)


# -------------------- PREDICTION TABLE --------------------

class Prediction(db.Model):

    __tablename__ = "prediction"

    prediction_id = db.Column(db.Integer, primary_key=True)
    patient_email = db.Column(db.String(100), nullable=False)
    disease = db.Column(db.String(100), nullable=False)
    result = db.Column(db.String(100), nullable=False)

    prediction_date = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )


# -------------------- APPOINTMENT TABLE --------------------

class Appointment(db.Model):

    __tablename__ = "appointment"

    appointment_id = db.Column(db.Integer, primary_key=True)

    patient_email = db.Column(db.String(100), nullable=False)

    doctor_name = db.Column(db.String(100), nullable=False)

    appointment_date = db.Column(db.String(20), nullable=False)

    appointment_time = db.Column(db.String(20), nullable=False)

    reason = db.Column(db.Text)

    status = db.Column(
        db.String(20),
        default="Pending"
    )


# -------------------- DOCTOR TABLE --------------------

class Doctor(db.Model):

    __tablename__ = "doctor"

    doctor_id = db.Column(db.Integer, primary_key=True)

    doctor_name = db.Column(db.String(100), nullable=False)

    specialization = db.Column(db.String(100), nullable=False)

    email = db.Column(
        db.String(100),
        unique=True,
        nullable=False
    )

    password = db.Column(db.String(100), nullable=False)

    phone = db.Column(db.String(15))

    status = db.Column(
        db.String(20),
        nullable=False,
        default="Pending"
    )


# -------------------- PRESCRIPTION TABLE --------------------

class Prescription(db.Model):

    __tablename__ = "prescription"

    prescription_id = db.Column(db.Integer, primary_key=True)

    patient_email = db.Column(db.String(100), nullable=False)

    doctor_name = db.Column(db.String(100), nullable=False)

    disease = db.Column(db.String(100))

    medicines = db.Column(db.Text)

    notes = db.Column(db.Text)

    prescription_date = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )


# -------------------- VIDEO CONSULTATION TABLE --------------------

class Consultation(db.Model):

    __tablename__ = "consultation"

    consultation_id = db.Column(
        db.Integer,
        primary_key=True
    )

    appointment_id = db.Column(
        db.Integer,
        db.ForeignKey("appointment.appointment_id"),
        unique=True,
        nullable=False
    )

    room_id = db.Column(
        db.String(100),
        unique=True,
        nullable=False,
        default=lambda: str(uuid.uuid4())
    )

    status = db.Column(
        db.String(20),
        nullable=False,
        default="Scheduled"
    )

    # Patient must explicitly provide consent
    emotion_consent = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    consent_given_at = db.Column(db.DateTime)

    started_at = db.Column(db.DateTime)

    ended_at = db.Column(db.DateTime)

    doctor_notes = db.Column(db.Text)

    report_summary = db.Column(db.Text)

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    appointment = db.relationship(
        "Appointment",
        backref=db.backref(
            "consultation",
            uselist=False
        )
    )

    emotion_records = db.relationship(
        "EmotionRecord",
        backref="consultation",
        cascade="all, delete-orphan",
        lazy=True
    )


# -------------------- EMOTION RECORD TABLE --------------------

class EmotionRecord(db.Model):

    __tablename__ = "emotion_record"

    emotion_id = db.Column(
        db.Integer,
        primary_key=True
    )

    consultation_id = db.Column(
        db.Integer,
        db.ForeignKey("consultation.consultation_id"),
        nullable=False
    )

    expression = db.Column(
        db.String(50),
        nullable=False
    )

    confidence = db.Column(
        db.Float,
        nullable=False
    )

    recorded_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )
