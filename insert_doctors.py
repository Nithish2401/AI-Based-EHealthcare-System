from app import app
from extensions import db
from model.models import Doctor

with app.app_context():

    if Doctor.query.count() == 0:

        doctors = [

            Doctor(
                doctor_name="Dr. Kumar",
                specialization="General Physician",
                email="kumar@hospital.com",
                password="1234",
                phone="9876543210"
            ),

            Doctor(
                doctor_name="Dr. Priya",
                specialization="Diabetologist",
                email="priya@hospital.com",
                password="1234",
                phone="9876543211"
            ),

            Doctor(
                doctor_name="Dr. Rahul",
                specialization="Cardiologist",
                email="rahul@hospital.com",
                password="1234",
                phone="9876543212"
            ),

            Doctor(
                doctor_name="Dr. Meena",
                specialization="Neurologist",
                email="meena@hospital.com",
                password="1234",
                phone="9876543213"
            )

        ]

        db.session.add_all(doctors)
        db.session.commit()

        print("Doctors Added Successfully!")

    else:

        print("Doctors already exist!")