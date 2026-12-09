"""Keep the original float32 index and graph on disk under the shared RAM limit."""

from tempfile import TemporaryFile

import numpy as np
from graphrag3way import search
from hipporag.HippoRAG import HippoRAG
from hipporag.embedding_store import EmbeddingStore


load_store = EmbeddingStore._load_data
prepare_hippo = HippoRAG.prepare_retrieval_objects
build_transition = search.transition_matrix


def mapped(values):
    # An unnamed local file releases its space automatically when closed and unmapped.
    with TemporaryFile() as file:
        result = np.memmap(file, dtype=values.dtype, mode="w+", shape=values.shape)
        result[:] = values
        result.flush()
    return result


def load(self):
    load_store(self)
    if self.embeddings.size:
        self.embeddings = mapped(self.embeddings)


def prepare(self):
    stores = (self.entity_embedding_store, self.chunk_embedding_store, self.fact_embedding_store)
    maps = tuple(store.embeddings for store in stores)
    prepare_hippo(self)
    for store, values, keys, attr in zip(
        stores, maps, (self.entity_node_keys, self.passage_node_keys, self.fact_node_keys),
        ("entity_embeddings", "passage_embeddings", "fact_embeddings"),
    ):
        if keys == list(store.hash_ids):
            # Reuse the float32 rows prepared by the evaluation loader in the same order.
            store.embeddings = values
            setattr(self, attr, values)


def transition(*args):
    matrix, dangling = build_transition(*args)
    matrix.data = mapped(matrix.data)
    matrix.indices = mapped(matrix.indices)
    matrix.indptr = mapped(matrix.indptr)
    return matrix, dangling


EmbeddingStore._load_data = load
HippoRAG.prepare_retrieval_objects = prepare
search.transition_matrix = transition
