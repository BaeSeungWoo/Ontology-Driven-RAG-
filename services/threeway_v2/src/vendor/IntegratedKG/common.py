from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F
from scipy import sparse
from transformers import AutoModel, AutoTokenizer


MAIN_DIR = Path(__file__).resolve().parent
REPO_DIR = MAIN_DIR.parent


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8") as f:
        for line_number, line in enumerate(f, start=1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{line_number} is not a JSON object")
            rows.append(row)
    return rows


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")


def parse_float_list(value: str) -> list[float]:
    values = [float(item.strip()) for item in value.split(",") if item.strip()]
    if not values:
        raise ValueError("At least one numeric value is required")
    return values


def resolve_device(value: str) -> torch.device:
    if value == "auto":
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")
    device = torch.device(value)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA was requested but is unavailable")
    return device


def mean_pooling(token_embeddings: torch.Tensor, attention_mask: torch.Tensor) -> torch.Tensor:
    masked = token_embeddings.masked_fill(~attention_mask[..., None].bool(), 0.0)
    return masked.sum(dim=1) / attention_mask.sum(dim=1)[..., None].clamp(min=1)


class ContrieverEncoder:
    def __init__(self, model_name: str, device: torch.device, max_length: int = 512) -> None:
        self.device = device
        self.max_length = max_length
        self.tokenizer = AutoTokenizer.from_pretrained(model_name, local_files_only=True)
        self.model = AutoModel.from_pretrained(model_name, local_files_only=True).to(device)
        self.model.eval()

    def encode(self, texts: list[str], batch_size: int, description: str) -> np.ndarray:
        from tqdm import tqdm

        batches = []
        starts = range(0, len(texts), batch_size)
        for start in tqdm(
            starts,
            total=(len(texts) + batch_size - 1) // batch_size,
            desc=description,
        ):
            batch = texts[start : start + batch_size]
            inputs = self.tokenizer(
                batch,
                padding=True,
                truncation=True,
                max_length=self.max_length,
                return_tensors="pt",
            )
            inputs = {key: value.to(self.device) for key, value in inputs.items()}
            with torch.inference_mode():
                outputs = self.model(**inputs)
                embeddings = mean_pooling(outputs.last_hidden_state, inputs["attention_mask"])
                embeddings = F.normalize(embeddings, p=2, dim=1)
            batches.append(embeddings.cpu().numpy().astype(np.float32))
        return np.vstack(batches)


def row_normalize(matrix: sparse.csr_matrix) -> tuple[sparse.csr_matrix, np.ndarray]:
    matrix = matrix.tocsr().astype(np.float32)
    row_sums = np.asarray(matrix.sum(axis=1)).ravel()
    inverse = np.zeros_like(row_sums, dtype=np.float32)
    nonzero = row_sums > 0
    inverse[nonzero] = 1.0 / row_sums[nonzero]
    return sparse.diags(inverse) @ matrix, nonzero


def undirected_csr(
    rows: np.ndarray,
    cols: np.ndarray,
    values: np.ndarray,
    shape: tuple[int, int],
) -> sparse.csr_matrix:
    different = rows != cols
    all_rows = np.concatenate([rows, cols[different]])
    all_cols = np.concatenate([cols, rows[different]])
    all_values = np.concatenate([values, values[different]]).astype(np.float32)
    matrix = sparse.coo_matrix((all_values, (all_rows, all_cols)), shape=shape).tocsr()
    matrix.sum_duplicates()
    return matrix
