"""The answer goes out before the pages it fetched are indexed.

A question the corpus cannot answer falls back to the public web, and the graph
used to index whatever it fetched before the request finished. `done` is the
event that releases the composer, so the browser stayed locked through work the
person asking had no interest in: embedding pages takes minutes. Measured on
one real question, `done` arrived at 674.5s and indexing finished at 704.6s, so
thirty of those seconds were spent waiting for nothing.

The Slack route made the same change first, in 4c8533d. This is that fix on the
streaming path, which is the one the browser uses.

The detached indexing itself is main's `_index_external_pages`, covered by
`test_graph_streaming.py`; these two pin that the stream still stops at the
answer.
"""

from __future__ import annotations

import api


class TestTheGraphStopsBeforeIndexing:
    def test_the_stream_interrupts_after_the_answering_node(self):
        """Without this the graph runs the indexing node inside the request and
        `done` waits for it."""
        import inspect

        source = inspect.getsource(api)
        assert 'interrupt_after=["final_stream"]' in source

    def test_the_interrupt_marker_is_not_treated_as_a_node(self):
        """The pause arrives as an update keyed `__interrupt__`. Timing it
        would put a stage nobody ran into the latency record."""
        import inspect

        source = inspect.getsource(api)
        assert 'node_name == "__interrupt__"' in source
