"""Підготувати синтетичну відповідь лише до тестового архіву synthetic_narou.zip."""

import argparse
import json
from pathlib import Path
from zipfile import ZipFile

SAMPLES = {
    "旅の物語です。": "Це історія про мандрівку.",
    "二十五歳の春《はる》は、風の駅に着いた。": "Двадцятип’ятирічна Хару прибула на Станцію Вітру.",
    "「朝の列車はまだですか」": "«Ранкового потяга ще не було?»",
    "＊ ＊ ＊": "⁂",
    "遠くで鐘が鳴った。": "Десь удалині задзвонив дзвін.",
}


CHAPTER_2 = {
    "春は風の駅で、白い封筒を見つけた。": "Хару знайшла білий конверт на Станції Вітру.",
    "「これは私への手紙だ」": "«Цей лист мені».",
    "ここまで読んでくださり、ありがとうございました。": "Дякую, що прочитали до цього місця.",
}


def synthetic_response(manifest, chapters):
    """Never present example data as a translation of arbitrary user material."""
    task = manifest.get("task")
    numbers = [chapter.get("number") for chapter in chapters]
    if (numbers not in ([1], [2], [1, 2]) or task not in ("translate", "analyze")
            or task == "analyze" and numbers != [1]):
        raise ValueError("Вибери тестові розділи 1–2 для перекладу або розділ 1 для аналізу.")
    translations = []
    evidence = []
    for chapter in chapters:
        paragraph_texts = SAMPLES if chapter["number"] == 1 else CHAPTER_2
        paragraphs = chapter["paragraphs"]
        if [p["text"] for p in paragraphs] != list(paragraph_texts):
            raise ValueError("Цей приклад працює лише з тестовими розділами.")
        translations += [{"id": p["id"], "text": paragraph_texts[p["text"]]} for p in paragraphs]
        if chapter["number"] == 1:
            evidence = [paragraphs[1]["id"]]
    response = {"package_id": manifest["package_id"]}
    if task == "translate":
        response["translations"] = translations
        if manifest.get("schema_version", 1) >= 2:
            return response
    if evidence:
        response["knowledge"] = [
            {"category": "character", "original": "春", "uk": "Хару", "chapter": 1,
             "aliases": [], "details": {"actual_age": 25}, "evidence": evidence},
            {"category": "term", "original": "風の駅", "uk": "Станція Вітру", "chapter": 1,
             "aliases": [], "details": {}, "evidence": evidence},
        ]
        response["summaries"] = [{"chapter": 1, "text": "Хару прибула на Станцію Вітру."}]
    return response


def load_part(archive, filename):
    if archive.namelist().count(filename) != 1 or archive.getinfo(filename).file_size > 1024 * 1024:
        raise ValueError(f"Неочікуваний розмір або дублікат {filename}.")
    with archive.open(filename) as file:
        data = file.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError(f"Завеликий файл {filename}.")
    return json.loads(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        with ZipFile(args.package) as archive:
            answer = synthetic_response(load_part(archive, "manifest.json"), load_part(archive, "chapters.json"))
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(answer, file, ensure_ascii=False, indent=2)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Не створено: {exc}\n")


if __name__ == "__main__":
    main()
