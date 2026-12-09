"""graphrag3way eval with a float32, single-copy HippoRAG embedding store (12-doc index OOMs at 32 GB)."""
import os, sys
import numpy as np, pyarrow.parquet as pq
from graphrag3way import settings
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
    parts = []
    for b in pf.iter_batches(batch_size=20000, columns=["embedding"]):
        col = b.column(0)
        parts.append(col.flatten().to_numpy().astype(np.float32).reshape(len(col), -1))
    self.embeddings = np.concatenate(parts) if parts else np.zeros((0, 0), np.float32); del parts
    self.hash_id_to_idx = {h: i for i, h in enumerate(self.hash_ids)}
    self.hash_id_to_row = {h: {"hash_id": h, "content": t} for h, t in zip(self.hash_ids, self.texts)}
    self.hash_id_to_text = dict(zip(self.hash_ids, self.texts))
    self.text_to_hash_id = {t: h for h, t in zip(self.hash_ids, self.texts)}
    print(f"[lowmem] {os.path.basename(self.filename)}: {self.embeddings.shape}", flush=True)

def get_embeddings(self, hash_ids, dtype=np.float32):
    if not hash_ids:
        return []
    idx = np.fromiter((self.hash_id_to_idx[h] for h in hash_ids), dtype=np.intp, count=len(hash_ids))
    return self.embeddings[idx].astype(dtype, copy=False)

es.EmbeddingStore._load_data = _load_data
es.EmbeddingStore.get_embeddings = get_embeddings
import gc, torch
_tl = torch.load
def _load(f, *a, **k):
    if str(f).endswith("all_pages.pt"):
        k["mmap"] = True
    return _tl(f, *a, **k)
torch.load = _load

from hipporag.HippoRAG import HippoRAG
_prep = HippoRAG.prepare_retrieval_objects
def prep(self, *a, **k):
    r = _prep(self, *a, **k)
    for store, keys, attr in ((self.entity_embedding_store, "entity_node_keys", "entity_embeddings"),
                              (self.chunk_embedding_store, "passage_node_keys", "passage_embeddings"),
                              (self.fact_embedding_store, "fact_node_keys", "fact_embeddings")):
        arr = np.asarray(getattr(self, attr), dtype=np.float32)
        if list(getattr(self, keys)) == list(store.hash_ids):
            store.embeddings = arr          # share one copy
        setattr(self, attr, arr)
        print(f"[lowmem] shared {attr}: {arr.shape} same_order={list(getattr(self, keys)) == list(store.hash_ids)}", flush=True)
    gc.collect()
    return r
HippoRAG.prepare_retrieval_objects = prep
from graphrag3way.cli import main
if __name__ == "__main__":
    main()
