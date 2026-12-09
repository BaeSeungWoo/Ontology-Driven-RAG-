"""Prepare read-only NumPy embedding files from a HippoRAG index bundle."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pyarrow.compute as pc
import pyarrow.parquet as pq


def _array_path(source: Path) -> Path:
    stat = source.stat()
    return source.with_name(f"{source.stem}.{stat.st_size}.{stat.st_mtime_ns}.npy")


def _open_array(path: Path, rows: int, width: int) -> np.memmap | None:
    try:
        values = np.load(path, mmap_mode="r", allow_pickle=False)
    except (OSError, ValueError, EOFError):
        return None
    if (isinstance(values, np.memmap) and values.shape == (rows, width)
            and values.dtype == np.float32 and values.flags.c_contiguous):
        return values


def open_prepared_embeddings(source: Path, *, rows: int, width: int) -> np.memmap | None:
    """Open only a usable sidecar for the current Parquet file."""
    try:
        path = _array_path(source)
    except OSError:
        return None
    return _open_array(path, rows, width)


def _prepare(source: Path, width: int) -> Path:
    target = _array_path(source)
    temporary = None
    try:
        with pq.ParquetFile(source) as parquet:
            rows = parquet.metadata.num_rows
            if _open_array(target, rows, width) is not None:
                return target

            with NamedTemporaryFile(dir=source.parent, suffix=".npy.tmp", delete=False) as output:
                temporary = Path(output.name)
                np.lib.format.write_array_header_2_0(output, {
                    "descr": np.dtype(np.float32).str,
                    "fortran_order": False,
                    "shape": (rows, width),
                })
                written = 0
                for batch in parquet.iter_batches(batch_size=4096, columns=["embedding"]):
                    column = batch.column(0)
                    if column.null_count or not pc.all(pc.equal(pc.list_value_length(column), width)).as_py():
                        raise ValueError(f"Invalid embedding row width in {source}")
                    flattened = column.flatten()
                    if flattened.null_count:
                        raise ValueError(f"Null embedding value in {source}")
                    np.asarray(flattened.to_numpy(), dtype=np.float32).tofile(output)
                    written += len(column)
                if written != rows:
                    raise ValueError(f"Wrong embedding row count in {source}")

        if _array_path(source) != target:
            raise ValueError(f"Embedding source changed during preparation: {source}")
        os.replace(temporary, target)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def prepare_embeddings(index_dir: Path) -> list[Path]:
    """Write each store using bounded Parquet batches and preserve its row order."""
    manifest = json.loads((index_dir / "manifest.json").read_text(encoding="utf-8"))
    model_dir = index_dir / manifest["hipporag_model_dir"]
    width = int(manifest["embedding_dim"])
    return [_prepare(model_dir / f"{kind}_embeddings/vdb_{kind}.parquet", width)
            for kind in ("entity", "chunk", "fact")]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index_dir", type=Path, help="3way index directory containing manifest.json")
    for path in prepare_embeddings(parser.parse_args().index_dir):
        print(path)
