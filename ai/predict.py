import joblib
import numpy as np

# Load the trained model
model = joblib.load("ai/diabetes_model.pkl")

def predict_diabetes(data):
    data = np.array(data).reshape(1, -1)
    prediction = model.predict(data)

    if prediction[0] == 1:
        return "Diabetic"
    else:
        return "Not Diabetic"