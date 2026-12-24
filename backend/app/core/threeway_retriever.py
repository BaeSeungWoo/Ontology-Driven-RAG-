"""Adapt the remote engine's explicit document search to the PDF viewer."""

from app.core.retriever import RetrievalItem, RetrievalResult
from app.core.threeway_v2 import search_threeway_v2, supports_threeway


class ThreewayRetriever:
    def __init__(self, config):
        self.config = config

    async def search(self, query, top_k=5, machine_code="ALL", *, source_files=None, threeway_rules=None):
        if not supports_threeway(self.config.id, machine_code, self.config.machines.get(machine_code, {})):
            raise ValueError("3way Ver2 검색에 해당하는 장비가 아닙니다.")
        if source_files == []:
            return RetrievalResult(items=[])
        hits = await search_threeway_v2(query, filenames=source_files, top_k=top_k,
                                        factory_id=self.config.id, machine_code=machine_code, threeway_rules=threeway_rules)
        return RetrievalResult(items=[
            RetrievalItem(id=hit["id"], text=hit["text"], score=None,
                          metadata={**hit["metadata"], "source_kind": "threeway", "chunk_id": hit["id"]},
                          extra={"threeway_branch": hit["branch"]})
            for hit in hits
        ])
