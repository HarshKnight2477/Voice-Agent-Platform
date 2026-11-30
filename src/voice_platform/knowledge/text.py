"""Small text helpers shared by search and the stand-in embedding model."""

from __future__ import annotations

# English filler words that say nothing about what the caller wants to know.
STOPWORDS = frozenset(
    "a an and are as at be but by can could do does for from have how i if in is it me my "
    "of on or our please so tell that the their there this to us was what when where which "
    "who why will with would you your hi hello ok okay yes no".split()
)
