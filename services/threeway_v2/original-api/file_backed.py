"""Keep the original float32 index and graph on disk under the shared RAM limit."""

from tempfile import TemporaryFile

import numpy as np
from graphrag3way import search
from hipporag.embedding_store import EmbeddingStore


load_store = EmbeddingStore._load_data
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
    if self.embeddings.size and not isinstance(self.embeddings, np.memmap):
        self.embeddings = mapped(self.embeddings)


def transition(*args):
    matrix, dangling = build_transition(*args)
    matrix.data = mapped(matrix.data)
    matrix.indices = mapped(matrix.indices)
    matrix.indptr = mapped(matrix.indptr)
    return matrix, dangling


EmbeddingStore._load_data = load
search.transition_matrix = transition
