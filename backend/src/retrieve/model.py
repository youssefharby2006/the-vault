from dataclasses import dataclass


@dataclass
class RetrievedChunk:
    id: str
    text: str
    source: str
    score: float
    # What a person would call the document this came from: the attachment's
    # own filename, or the task's name for a description or a comment thread.
    # The chunker writes it into the chunk's metadata; without it a citation
    # reads as the storage address, which is a URL with a UUID in it.
    title: str = ""
    # The raw cosine similarity from the dense search, kept because `score`
    # cannot answer "did we find anything at all". `score` is reciprocal rank
    # fusion, which is arithmetic on positions: the top three of every query
    # come back around 0.0131, 0.0129, 0.0127 whether the match is exact or
    # absurd, so nothing downstream can threshold on it. This varies with how
    # close the passage actually is, which is what FR-9 needs to route between
    # answering, the fallback and an honest "not found". Zero when the chunk
    # was found by the keyword half alone.
    semantic_score: float = 0.0
    # The keyword half's ts_rank_cd, for the same reason from the other side.
    keyword_score: float = 0.0
    collection: str = ""
    source_pipeline: str | None = None
