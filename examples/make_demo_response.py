"""Create a synthetic AI response for chapter 1 of synthetic_narou.zip only."""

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


def synthetic_response(manifest, chapters):
    """Never present example data as a translation of arbitrary user material."""
    if (manifest.get("task") != "translate" or len(chapters) != 1 or
            chapters[0].get("number") != 1):
        raise ValueError("Вибери лише розділ №1 із синтетичного ZIP і завдання перекладу.")
    paragraphs = chapters[0]["paragraphs"]
    if [p["text"] for p in paragraphs] != list(SAMPLES):
        raise ValueError("Цей підготовлений приклад працює лише з тестовим розділом.")
    evidence = [paragraphs[1]["id"]]
    return {
        "package_id": manifest["package_id"],
        "translations": [{"id": p["id"], "text": SAMPLES[p["text"]]} for p in paragraphs],
        "knowledge": [
            {"category": "character", "original": "春", "uk": "Хару", "chapter": 1,
             "aliases": [], "details": {"actual_age": 25}, "evidence": evidence},
            {"category": "term", "original": "風の駅", "uk": "Станція Вітру", "chapter": 1,
             "aliases": [], "details": {}, "evidence": evidence},
        ],
        "summaries": [{"chapter": 1, "text": "Хару прибула на Станцію Вітру."}],
    }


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
