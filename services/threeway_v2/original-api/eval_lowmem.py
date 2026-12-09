"""graphrag3way eval with a float32, single-copy HippoRAG embedding store (12-doc index OOMs at 32 GB)."""
import os, sys
from pathlib import Path
import numpy as np, pyarrow.parquet as pq
from graphrag3way import settings
from graphrag3way.embedding_files import open_prepared_embeddings
sys.path.insert(0, str(settings.VENDOR / "MMGR"))
import hipporag.embedding_store as es

def _load_data(self):
    if not os.path.exists(self.filename):
        self.hash_ids, self.texts, self.embeddings = [], [], np.zeros((0, 0), np.float32)
        self.hash_id_to_idx, self.hash_id_to_row = {}, {}
        return
    pf = pq.ParquetFile(self.filename)
    meta = pf.read(columns=["hash_id", "content"])
    self.hash_ids = meta.column("hash_id").to_pylist(); self.texts = meta.column("content").to_pylist(); del meta
    self.embeddings = open_prepared_embeddings(
        Path(self.filename), rows=len(self.hash_ids), width=settings.EMBED_DIM
    )
    if self.embeddings is None:
        parts = []
        for batch in pf.iter_batches(batch_size=20000, columns=["embedding"]):
            column = batch.column(0)
            parts.append(column.flatten().to_numpy().astype(np.float32).reshape(len(column), -1))
        self.embeddings = np.concatenate(parts) if parts else np.zeros((0, 0), np.float32)
    self.hash_id_to_idx = {h: i for i, h in enumerate(self.hash_ids)}
    self.hash_id_to_row = {h: {"hash_id": h, "content": t} for h, t in zip(self.hash_ids, self.texts)}
    self.hash_id_to_text = dict(zip(self.hash_ids, self.texts))
    self.text_to_hash_id = {t: h for h, t in zip(self.hash_ids, self.texts)}
    mode = "prepared mmap" if isinstance(self.embeddings, np.memmap) else "parquet fallback"
    print(f"[lowmem] {os.path.basename(self.filename)}: {self.embeddings.shape} ({mode})", flush=True)

def get_embeddings(self, hash_ids, dtype=np.float32):
    if not hash_ids:
        return []
    idx = np.fromiter((self.hash_id_to_idx[h] for h in hash_ids), dtype=np.intp, count=len(hash_ids))
    return self.embeddings[idx].astype(dtype, copy=False)

es.EmbeddingStore._load_data = _load_data
es.EmbeddingStore.get_embeddings = get_embeddings
import torch
_tl = torch.load
def _load(f, *a, **k):
    if str(f).endswith("all_pages.pt"):
        k["mmap"] = True
    return _tl(f, *a, **k)
torch.load = _load

from graphrag3way.cli import main
if __name__ == "__main__":
    main()
