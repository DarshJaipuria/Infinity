"""Example plugin. Copy to plugins/my_tools.py (files starting with "_" are ignored) and restart Infinity.

The schema the model sees is generated from the type hints and the docstring - nothing else to write.
"""
from core.tool_registry import tool


@tool(category="plugins")
def word_count(text: str) -> str:
    """Count the words in a piece of text.

    Args:
        text: the text to count
    """
    return str(len(text.split()))
