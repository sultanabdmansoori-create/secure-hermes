"""Files the agent makes: Word, PDF, Excel, PowerPoint, HTML, CSV, Markdown, JSON and text (ADR-35).

The agent has no terminal and no code execution (§K: the gateway restores real values into tool
arguments, and code could send them anywhere or read another user's folder). Instead it calls one
tool, ``make_file``, with a document spec or a Markdown/CSV source; this package renders the file
on this machine, inside the user's folder.
"""
