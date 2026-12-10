"""Prepare read-only NumPy embedding files from a HippoRAG index bundle."""

from __future__ import annotations

import argparse
import hashlib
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


def _portable_path(source: Path) -> Path:
    with source.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(-8, os.SEEK_END)
        trailer = stream.read(8)
        length = int.from_bytes(trailer[:4], "little")
        if trailer[4:] != b"PAR1" or not 0 < length <= size - 8:
            raise ValueError(f"Invalid Parquet footer: {source}")
        stream.seek(-8 - length, os.SEEK_END)
        fingerprint = hashlib.sha256(stream.read(length)).hexdigest()
    return source.with_name(f"{source.stem}.{size}.{fingerprint}.npy")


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
        values = _open_array(_array_path(source), rows, width)
        return values if values is not None else _open_array(_portable_path(source), rows, width)
    except (OSError, ValueError):
        return None


def _prepare(source: Path, width: int, portable: bool) -> Path:
    identity = _array_path(source)
    target = _portable_path(source) if portable else identity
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

        if _array_path(source) != identity:
            raise ValueError(f"Embedding source changed during preparation: {source}")
        os.replace(temporary, target)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def prepare_embeddings(index_dir: Path, *, portable: bool = False) -> list[Path]:
    """Write each store using bounded Parquet batches and preserve its row order."""
    manifest = json.loads((index_dir / "manifest.json").read_text(encoding="utf-8"))
    model_dir = index_dir / manifest["hipporag_model_dir"]
    width = int(manifest["embedding_dim"])
    return [_prepare(model_dir / f"{kind}_embeddings/vdb_{kind}.parquet", width, portable)
            for kind in ("entity", "chunk", "fact")]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index_dir", type=Path, help="3way index directory containing manifest.json")
    parser.add_argument("--portable", action="store_true", help="Support bundles extracted with different timestamps")
    args = parser.parse_args()
    for path in prepare_embeddings(args.index_dir, portable=args.portable):
        print(path)
