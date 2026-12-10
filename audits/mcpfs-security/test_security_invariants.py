"""Static security regression probes for the pinned upstream MCPFS source.

These are source-level regression guards, not exploit demonstrations.
"""
from pathlib import Path
import os
import unittest

ROOT = Path(os.environ.get("MCPFS_SOURCE", "/tmp/mcpfs"))
SESSION = (ROOT / "vfs/src/session.rs").read_text(encoding="utf-8")
MCP = (ROOT / "vfs/src/mcp.rs").read_text(encoding="utf-8")
VFS = (ROOT / "vfs/src/lib.rs").read_text(encoding="utf-8")


class SecurityInvariantTests(unittest.TestCase):
    def test_stdio_child_uses_minimal_environment(self):
        """A stdio backend should start from a clean env and receive explicit vars."""
        start = MCP.index("pub(crate) async fn connect(")
        end = MCP.index("let transport = StdioTransport::spawn(cmd)?;", start)
        block = MCP[start:end]
        self.assertIn(".env_clear()", block,
                      "stdio child inherits unspecified parent environment variables")

    def test_tool_invocation_enforces_authority_allowlist(self):
        """Authorization must be checked at invocation, not only in directory listing."""
        start = VFS.index("pub async fn invoke(")
        end = VFS.index("\n    }", start)
        block = VFS[start:end]
        controls = ("allowlist", "capability", "authorize", "is_allowed")
        self.assertTrue(any(word in block.lower() for word in controls),
                        "invoke() has no visible per-tool authority check")

    def test_legacy_bearer_token_path_validates_token(self):
        """Legacy bearer token must receive the same validation as explicit tokens."""
        start = SESSION.index("fn bearer_token(&self)")
        end = SESSION.index("\n    }", start)
        block = SESSION[start:end]
        legacy = block[block.index("else if self.name.is_none()"):]
        self.assertIn("is_ascii_graphic", legacy,
                      "legacy MCPFS_BEARER_TOKEN bypasses token character validation")

    def test_tool_catalog_has_change_notification_handling(self):
        """Tool catalog changes need an explicit invalidation/refresh path."""
        self.assertTrue(
            "on_tool_list_changed" in MCP or "on_tools_list_changed" in MCP,
            "no tool-list-changed notification handler found"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
