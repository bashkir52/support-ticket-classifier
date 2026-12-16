import argparse
import csv
from pathlib import Path
from tempfile import TemporaryDirectory

import joblib
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.pipeline import Pipeline

from app.classifier import MODEL_PATH

DATASET_PATH = MODEL_PATH.with_name("tickets.csv")


def read_split(split: str) -> tuple[list[str], list[str]]:
    with DATASET_PATH.open(encoding="utf-8", newline="") as file:
        rows = [row for row in csv.DictReader(file) if row["split"] == split]
    return [row["text"] for row in rows], [row["category_code"] for row in rows]


def print_metrics(pipeline: Pipeline, split: str) -> None:
    texts, categories = read_split(split)
    predictions = pipeline.predict(texts)
    labels = pipeline.classes_
    report = classification_report(categories, predictions, labels=labels, output_dict=True, zero_division=0)
    print(f"{split}: {len(texts)} обращений, Macro-F1: {report['macro avg']['f1-score']:.4f}")
    print("Категория  precision  recall")
    for label in labels:
        row = report[label]
        print(f"{label:10} {row['precision']:.4f}     {row['recall']:.4f}")
    print("Матрица ошибок в порядке категорий выше")
    print(confusion_matrix(categories, predictions, labels=labels))


def train() -> None:
    texts, categories = read_split("train")
    # Символьные фрагменты позволяют учитывать разные окончания слов.
    pipeline = Pipeline([
        ("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5))),
        ("classifier", LogisticRegression(C=10.0)),
    ])
    pipeline.fit(texts, categories)
    print_metrics(pipeline, "validation")

    # Заменяем рабочий файл только после успешной записи всего Pipeline.
    with TemporaryDirectory(dir=MODEL_PATH.parent) as directory:
        temporary_model = Path(directory) / MODEL_PATH.name
        joblib.dump(pipeline, temporary_model, compress=3)
        temporary_model.replace(MODEL_PATH)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Обучение и оценка классификатора обращений")
    parser.add_argument("command", choices=("train", "evaluate"))
    args = parser.parse_args(argv)

    if args.command == "train":
        train()
    elif MODEL_PATH.is_file():
        print_metrics(joblib.load(MODEL_PATH), "test")
    else:
        parser.error("Модель отсутствует. Выполните python -m tools.model train")


if __name__ == "__main__":
    main()
