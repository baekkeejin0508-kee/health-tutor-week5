"""Render downloads of the saved work for a student or authorized teacher."""

import streamlit as st

from learning_record import learning_record_fields, learning_record_pdf, learning_record_xlsx


def render_learning_record(snapshot, submissions, *, key, teacher=False, private_labels=()):
    fields = learning_record_fields(snapshot, submissions, teacher=teacher, private_labels=private_labels)
    excel_column, pdf_column = st.columns(2)
    with excel_column:
        st.download_button("학습기록 엑셀(.xlsx) 받기", learning_record_xlsx(fields),
                           file_name="HEALTH_QUEST_개인_통합학습기록.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           key=f"save_learning_xlsx_{key}", icon=":material/download:", on_click="ignore",
                           width="stretch")
    try:
        pdf = learning_record_pdf(fields)
    except Exception:
        with pdf_column:
            st.warning("PDF를 만들지 못했습니다. 잠시 뒤 다시 시도해 주세요.")
        return
    with pdf_column:
        st.download_button("학습기록 PDF 받기", pdf, file_name="HEALTH_QUEST_개인_통합학습기록.pdf",
                           mime="application/pdf", key=f"save_learning_pdf_{key}",
                           icon=":material/download:", on_click="ignore", width="stretch")
    if st.toggle("학습기록 PDF 미리보기", key=f"preview_learning_pdf_{key}"):
        st.pdf(pdf, key=f"learning_pdf_{key}", alt="개인 통합 학습기록")
