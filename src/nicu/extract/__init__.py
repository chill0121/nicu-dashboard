"""Note fact extraction: schema, prompt and quote guard (spec section 10.3).

Model output must be validated only through `parse_facts`: its errors carry no input text.
"""

from nicu.extract.schema import InvalidFacts, parse_facts

__all__ = ["InvalidFacts", "parse_facts"]
