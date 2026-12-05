"""Existing public HEALTH QUEST deployment with student access codes."""

import streamlit as st


if st.query_params.get("demo") == "1":
    from presentation_demo import render_presentation_demo

    render_presentation_demo()
else:
    from firebase_integration import PRODUCTION_CLASSROOM
    from integrated_app_runtime import run_integrated_app

    run_integrated_app(firebase_required=True, student_login_mode="access_code", classroom_cohort=PRODUCTION_CLASSROOM)
