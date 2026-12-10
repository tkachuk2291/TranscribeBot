import re
from datetime import datetime

from docx import Document
from docx.shared import Pt, RGBColor

from claude import fmt_time

LABELS = {
    "uk": {"context": "Контекст", "summary": "Коротко", "key": "Головне", "decisions": "Рішення",
           "actions": "Завдання", "questions": "Відкриті питання", "people": "Учасники", "transcript": "Розшифровка",
           "length": "Тривалість", "date": "Дата", "when": "строк"},
    "en": {"context": "Context", "summary": "Summary", "key": "Key points", "decisions": "Decisions",
           "actions": "Action items", "questions": "Open questions", "people": "Participants", "transcript": "Transcript",
           "length": "Length", "date": "Date", "when": "due"},
}
RU = {"context": "Контекст", "summary": "Кратко", "key": "Главное", "decisions": "Решения",
      "actions": "Задачи", "questions": "Открытые вопросы", "people": "Участники", "transcript": "Расшифровка",
      "length": "Длительность", "date": "Дата", "when": "срок"}
COLORS = [RGBColor(0x1F, 0x5F, 0xBF), RGBColor(0xB3, 0x40, 0x1A), RGBColor(0x2E, 0x7D, 0x32),
          RGBColor(0x7B, 0x1F, 0xA2), RGBColor(0x00, 0x83, 0x8F), RGBColor(0x8D, 0x6E, 0x00)]


def turns(segments: list[dict], analysis: dict) -> list[dict]:
    marks = sorted(
        ((int(t.get("from", 0)), str(t.get("speaker", "S1"))) for t in analysis.get("turns") or []
         if isinstance(t, dict) and str(t.get("from", "")).lstrip("-").isdigit()),
        key=lambda x: x[0],
    ) or [(0, "S1")]
    if marks[0][0] > 0:
        marks.insert(0, (0, marks[0][1]))
    result: list[dict] = []
    for i, seg in enumerate(segments):
        speaker = marks[0][1]
        for start, who in marks:
            if start <= i:
                speaker = who
            else:
                break
        if result and result[-1]["speaker"] == speaker:
            result[-1]["text"] += " " + seg["text"]
            result[-1]["end"] = seg["end"]
        else:
            result.append({"speaker": speaker, "start": seg["start"], "end": seg["end"], "text": seg["text"]})
    return result


def safe_filename(title: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\n\r\t]+', " ", title).strip()[:80] or "Расшифровка"
    return name


def heading(doc: Document, text: str, level: int = 1) -> None:
    doc.add_heading(text, level=level)


def bullets(doc: Document, items: list) -> None:
    for item in items:
        doc.add_paragraph(str(item), style="List Bullet")


def build(path: str, segments: list[dict], analysis: dict, language: str, duration: float, source: str) -> str:
    lang = str(analysis.get("language") or language or "ru")[:2]
    t = LABELS.get(lang, RU)
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    title = str(analysis.get("title") or source or t["transcript"])
    doc.add_heading(title, level=0)
    meta = doc.add_paragraph()
    meta.add_run(f"{t['length']}: {fmt_time(duration)}  ·  {t['date']}: {datetime.now():%d.%m.%Y %H:%M}  ·  {source}").italic = True

    people = [p for p in analysis.get("participants") or [] if isinstance(p, dict)]
    names = {str(p.get("id")): str(p.get("name") or p.get("id")) for p in people}
    colors = {str(p.get("id")): COLORS[i % len(COLORS)] for i, p in enumerate(people)}

    if analysis.get("context"):
        heading(doc, t["context"])
        doc.add_paragraph(str(analysis["context"]))
    if people:
        heading(doc, t["people"])
        for p in people:
            para = doc.add_paragraph(style="List Bullet")
            run = para.add_run(str(p.get("name") or p.get("id")))
            run.bold = True
            run.font.color.rgb = colors[str(p.get("id"))]
            if p.get("role"):
                para.add_run(f" — {p['role']}")
    if analysis.get("summary"):
        heading(doc, t["summary"])
        for chunk in str(analysis["summary"]).split("\n\n"):
            if chunk.strip():
                doc.add_paragraph(chunk.strip())
    for key, label in (("key_points", t["key"]), ("decisions", t["decisions"]), ("open_questions", t["questions"])):
        items = [x for x in analysis.get(key) or [] if str(x).strip()]
        if items:
            heading(doc, label)
            bullets(doc, items)
    actions = [a for a in analysis.get("action_items") or [] if isinstance(a, dict) and a.get("what")]
    if actions:
        heading(doc, t["actions"])
        for a in actions:
            para = doc.add_paragraph(style="List Bullet")
            who = names.get(str(a.get("who")), str(a.get("who") or "")).strip()
            if who:
                para.add_run(who + ": ").bold = True
            para.add_run(str(a["what"]))
            if str(a.get("when") or "").strip():
                para.add_run(f" ({t['when']}: {a['when']})").italic = True

    doc.add_page_break()
    heading(doc, t["transcript"])
    for turn in turns(segments, analysis):
        para = doc.add_paragraph()
        para.paragraph_format.space_after = Pt(6)
        stamp = para.add_run(f"[{fmt_time(turn['start'])}] ")
        stamp.font.size = Pt(9)
        stamp.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
        who = para.add_run(names.get(turn["speaker"], turn["speaker"]) + ": ")
        who.bold = True
        if turn["speaker"] in colors:
            who.font.color.rgb = colors[turn["speaker"]]
        para.add_run(turn["text"])
    doc.save(path)
    return title
