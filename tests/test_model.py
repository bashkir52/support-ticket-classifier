import csv
from shutil import copyfile

import pytest
from fastapi.testclient import TestClient
from joblib import load

from app import main
from tools import model
from tools.model import MODEL_PATH


def test_train_and_evaluate_use_separate_splits(tmp_path, monkeypatch, capsys):
    dataset_path = tmp_path / "tickets.csv"
    model_path = tmp_path / "model.joblib"
    monkeypatch.setattr(model, "DATASET_PATH", dataset_path)
    monkeypatch.setattr(model, "MODEL_PATH", model_path)

    with dataset_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["text", "category_code", "split"])
        writer.writerows([
            ("пароль пароль", "account", "train"),
            ("оплата оплата", "payments", "train"),
            ("ошибка ошибка", "technical", "train"),
            ("пароль шершень", "account", "validation"),
            ("оплата", "payments", "validation"),
            ("ошибка", "technical", "validation"),
            ("пароль одуванчик", "account", "test"),
            ("ошибка", "payments", "test"),
            ("оплата", "technical", "test"),
        ])

    model.main(["train"])
    assert "validation: 3" in capsys.readouterr().out
    pipeline = load(model_path)
    vocabulary = pipeline.named_steps["tfidf"].vocabulary_
    assert "шерш" not in vocabulary
    assert "одува" not in vocabulary
    assert pipeline.predict_proba(["пароль"]).shape == (1, 3)

    model.main(["evaluate"])
    report = capsys.readouterr().out
    assert "test: 3" in report
    assert "Macro-F1: 0.3333" in report
    assert "precision" in report and "recall" in report
    assert "[[1 0 0]\n [0 0 1]\n [0 1 0]]" in report


def test_classifier_uses_saved_pipeline_at_startup(tmp_path, monkeypatch):
    model_path = tmp_path / "model.joblib"
    copyfile(MODEL_PATH, model_path)
    pipeline = load(model_path)
    monkeypatch.setattr(main, "MODEL_PATH", model_path, raising=False)
    monkeypatch.setenv("DB_PASSWORD", "unused-test-password")

    app = main.create_app()
    with TestClient(app):
        model_path.unlink()
        for message, expected_category in (
            ("Не могу войти в личный кабинет: забыл пароль.", "account"),
            ("С моей карты дважды списали деньги за подписку.", "payments"),
            ("Приложение вылетает при открытии и показывает ошибку.", "technical"),
        ):
            category, confidence = app.state.classifier.predict(message)
            expected_column = pipeline.classes_.tolist().index(expected_category)
            assert category == expected_category
            assert type(confidence) is float
            assert confidence == pytest.approx(pipeline.predict_proba([message])[0, expected_column])


@pytest.mark.parametrize("damaged_file", [False, True], ids=["missing", "corrupt"])
def test_application_starts_without_a_readable_model(tmp_path, monkeypatch, damaged_file):
    model_path = tmp_path / "model.joblib"
    if damaged_file:
        model_path.write_bytes(b"invalid model")
    monkeypatch.setattr(main, "MODEL_PATH", model_path, raising=False)
    monkeypatch.setenv("DB_PASSWORD", "unused-test-password")

    app = main.create_app()
    with TestClient(app) as client:
        assert client.get("/openapi.json").status_code == 200
        assert app.state.classifier is None
