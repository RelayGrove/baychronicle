"""Shared project identity and strict JSON policy parsing."""

PROJECT = "baychronicle"


def unique_keys(pairs):
    mapping = dict(pairs)
    if len(mapping) != len(pairs):
        raise ValueError("duplicate policy key")
    return mapping
