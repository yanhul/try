"""Static security regression probes for the pinned upstream MCPFS source.

These tests deliberately fail when required controls are absent. They do not
claim runtime exploitability; they identify missing enforcement points.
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
        """Child must start from a clean env and receive explicit allowlisted vars."""
        start = SESSION.index('let mut cmd = tokio::process::Command::new(exe)')
        end = SESSION.index('let transport = StdioTransport::spawn(cmd)?;', start)
        block = SESSION[start:end]
        self.assertIn(".env_clear()", block,
                      "stdio child inherits parent environment: env_clear missing")

    def test_tool_invocation_enforces_authority_allowlist(self):
        """Authorization must be checked at invocation, not just hidden in listing."""
        start = VFS.index("pub async fn invoke(")
        end = VFS.index("\n    }", start)
        block = VFS[start:end]
        controls = ("allowlist", "capability", "authorize", "is_allowed")
        self.assertTrue(any(word in block.lower() for word in controls),
                        "invoke() validates inode/handle but has no visible authority check")

    def test_explicit_and_legacy_bearer_paths_share_validation(self):
        """Legacy token path must not bypass non-empty/character validation."""
        start = SESSION.index("fn bearer_token(&self)")
        end = SESSION.index("\n    }", start)
        block = SESSION[start:end]
        self.assertIn("is_ascii_graphic", block,
                      "legacy MCPFS_BEARER_TOKEN path does not share explicit token validation")

    def test_tool_catalog_has_change_notification_handling(self):
        """Tool catalog changes need an explicit invalidation/refresh path."""
        self.assertTrue(
            "on_tool_list_changed" in MCP or "on_tools_list_changed" in MCP,
            "no tool-list-changed notification handler found"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
