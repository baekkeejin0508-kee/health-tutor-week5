"""Excel export using the existing HEALTH QUEST learning-record template."""

from io import BytesIO
from textwrap import wrap

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.properties import PageSetupProperties

REPORT_TITLE = "개인 통합 학습기록"


def learning_record_xlsx(fields, title=REPORT_TITLE):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = title
    sheet.append([title])
    sheet.merge_cells("A1:B1")
    sheet.append(["학습 항목", "저장된 기록"])
    for row_number in (1, 2):
        for cell in sheet[row_number]:
            cell.fill = PatternFill("solid", fgColor="203B63")
            cell.font = Font(name="맑은 고딕", color="FFFFFF", bold=True, size=16 if row_number == 1 else 11)
            cell.alignment = Alignment(vertical="center", indent=1)
    sheet.row_dimensions[1].height = 34
    sheet.row_dimensions[2].height = 26
    for label, value in fields:
        clean = ILLEGAL_CHARACTERS_RE.sub("", value) or "—"
        # Keep long submissions readable within Excel's maximum row height.
        lines = [line for paragraph in clean.split("\n") for line in (wrap(paragraph, 50, replace_whitespace=False) or [""])]
        for start in range(0, len(lines), 18):
            block = lines[start:start + 18]
            sheet.append([label if start == 0 else f"{label} (계속)", "\n".join(block)])
            row = sheet.max_row
            sheet[f"B{row}"].data_type = "s"
            for cell in sheet[row]:
                cell.alignment = Alignment(vertical="top", wrap_text=True, indent=1)
                cell.font = Font(name="맑은 고딕", color="254868" if cell.column == 1 else "182E45", bold=cell.column == 1)
                cell.fill = PatternFill("solid", fgColor="EAF2FC" if cell.column == 1 else "F7FAFD" if row % 2 == 0 else "FFFFFF")
            sheet.row_dimensions[row].height = max(27, 16 * len(block) + 8)
    sheet.column_dimensions["A"].width = 27
    sheet.column_dimensions["B"].width = 104
    sheet.freeze_panes = "B3"
    sheet.sheet_view.showGridLines = False
    sheet.print_title_rows = "1:2"
    sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
