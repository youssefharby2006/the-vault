"""Slack slash command in front of /api/ask.

One outbound Socket Mode connection, one command, one non-streaming call to
the API per question. Nothing here knows about retrieval or generation.
"""
