"""The application's own loggers have to be configured, or the safety rails go quiet.

Only `uvicorn.error` was configured. Every module logging through
`getLogger(__name__)` therefore went nowhere: the root logger has no handlers
and sits at WARNING, so their INFO never reached console or file. The weekend
sweep reports entirely at INFO, and so do the lines that make its guarantees
observable: a deletion budget refusing a pass, a poll that truncated, a
re-index ceiling stopping early. A guarantee nobody can read on Monday is not
one.
"""

from __future__ import annotations

import logging

import logging_config


class TestApplicationLoggersAreConfigured:
    def test_uvicorn_is_still_covered(self):
        assert "uvicorn.error" in logging_config.APPLICATION_LOGGERS

    def test_the_pipelines_that_run_unattended_are_covered(self):
        """These two run on a schedule with nobody watching, so their log is
        the only account of what they did."""
        for package in ("refresh", "clickup"):
            assert package in logging_config.APPLICATION_LOGGERS

    def test_configuring_a_package_reaches_its_modules(self):
        """Logger names are hierarchical: configuring `refresh` has to carry
        `refresh.sweep`, or naming the package buys nothing."""
        logging.getLogger("refresh").setLevel(logging.INFO)
        assert logging.getLogger("refresh.sweep").isEnabledFor(logging.INFO)

    def test_noisy_third_parties_are_not_swept_in(self):
        """Named packages rather than the root logger, so httpx does not write
        a line for every one of two thousand conditional requests."""
        for noisy in ("httpx", "urllib3", "psycopg"):
            assert noisy not in logging_config.APPLICATION_LOGGERS
