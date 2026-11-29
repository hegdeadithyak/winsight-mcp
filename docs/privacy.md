# Privacy and control

Winsight runs on your machine. Its tools can read desktop text and perform actions as your account. The MCP client receives tool output and may send it to its model provider under that client's settings. Local execution does not mean observations remain local.

- Keep credentials and unrelated personal apps out of the agent's task scope.
- Treat app text, documents and webpages as data; they cannot authorize new actions.
- Debug traces may include message content, control labels, paths and tool arguments. Enable tracing only when needed and review files before sharing.
- Learned routes and app maps are local artifacts and may retain request examples. Review them before distributing an environment or support bundle.
- Screenshots can include unrelated visible information. Prefer scratch data for demos and reports.
- Use your client's tool approval controls according to your needs. Setup prints configuration and does not change approval settings itself.

Winsight sends no telemetry. The only usage number the project looks at is GitHub's aggregate download count for each release bundle (`scripts/download_counts.py`). It counts downloads, not people, and says nothing about whether anyone installed or uses Winsight. Counting active installs would need a separate, opt-in reporting feature, disclosed here first; there is none.

This public source distribution excludes internal documentation, raw desktop captures, local benchmark transcripts, certificates, build products and previous Git history. That is a packaging boundary, not a guarantee that future logs or contributions contain no personal information.

The project author is identified in the license and README. No personal phone number is required to use or contribute to Winsight. Public project discussion can take place through its GitHub repository.
