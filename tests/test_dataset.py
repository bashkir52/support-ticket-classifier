import csv
import re
import unicodedata
from collections import Counter
from pathlib import Path


DATASET = Path(__file__).resolve().parents[1] / "data" / "tickets.csv"
CATEGORY_CODES = ("account", "payments", "technical")
SPLIT_SIZES = {"train": 60, "validation": 20, "test": 20}


def test_dataset_has_expected_schema_splits_and_unique_texts():
    assert DATASET.is_file(), "Отсутствует data/tickets.csv"

    with DATASET.open(encoding="utf-8", newline="") as file:
        reader = csv.reader(file, strict=True)
        assert next(reader, None) == ["text", "category_code", "split"]
        rows = list(reader)

    assert len(rows) == 300
    counts = Counter()
    seen_texts = {}
    for line_number, row in enumerate(rows, start=2):
        assert len(row) == 3, f"Строка {line_number}: ожидаются три поля"
        text, category, split = row
        assert 10 <= len(text.strip()) <= 5000, f"Строка {line_number}: длина текста"
        assert re.search(r"[а-яё]", text, re.IGNORECASE), f"Строка {line_number}: нет русского текста"

        normalized = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
        key = tuple(re.findall(r"[^\W_]+", normalized))
        assert key not in seen_texts, (
            f"Строка {line_number}: дубликат строки {seen_texts[key]}"
        )
        seen_texts[key] = line_number
        counts[category, split] += 1

    assert counts == {
        (category, split): size
        for category in CATEGORY_CODES
        for split, size in SPLIT_SIZES.items()
    }
