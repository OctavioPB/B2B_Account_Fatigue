"""Agents read and propose. Code decides and executes (ADR 0010).

Nothing in this package can contact an account, change a limit or write to another
system. agents/tests/test_boundaries.py checks the imports.
"""
