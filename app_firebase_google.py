"""HEALTH QUEST with Google student and teacher login."""

from firebase_integration import PRODUCTION_GOOGLE_CLASSROOM
from integrated_app_runtime import run_integrated_app


run_integrated_app(firebase_required=True, student_login_mode="google", classroom_cohort=PRODUCTION_GOOGLE_CLASSROOM)
