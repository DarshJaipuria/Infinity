"""Old tool names from the functions/ layer, mapped onto the current tools.

Argument names are translated by the registry's shared alias table (core/tool_registry.py:
DEFAULT_ARG_ALIASES) and its camelCase matching, e.g. filePath -> path, oldString -> old_text.
Delete a line here once nothing calls that old name any more.
"""
from . import registry

for _alias, _target in {
    "list_dir": "list_folder",
    "search_dir": "find_item",
    "file_search": "find_item",
    "rename_file": "rename_item",
    "rename_dir": "rename_item",
    "delete_file": "delete_item",
    "delete_dir": "delete_item",
    "read_plain_text": "read_file",
    "replace_string_in_file": "patch_file",
    "fetch_url_content": "read_webpage",
    "view_screen": "take_screenshot",
}.items():
    registry.add_alias(_alias, _target)
