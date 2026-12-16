from pathlib import Path

import joblib

MODEL_PATH = Path(__file__).resolve().parents[1] / "data" / "model.joblib"

class Classifier:
    def __init__(self, model_path: Path) -> None:
        self._pipeline = joblib.load(model_path)

    def predict(self, text: str) -> tuple[str, float]:
        """Вернуть код наиболее вероятной категории и её вероятность."""
        probabilities = self._pipeline.predict_proba([text])[0]
        index = probabilities.argmax()
        return str(self._pipeline.classes_[index]), float(probabilities[index])
