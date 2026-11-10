"""sh-docs: turn attachments into text inside the trust boundary (architecture §B, §D steps 1 and 4).

Every attachment (PDF, Word, PowerPoint, Excel, e-mail, text formats, images and scans) is
converted to plain text locally: its text, tables, notes, headers and footers, plus, for images,
a transcription and a description from the local vision model. Sensitivity labels are read from
document metadata and markings. The text then goes through the normal masking pipeline, so the
cloud model can reason about an attachment without seeing its originals or its pixels (ADR-17).
Images are read by the local lane, which in this build is Core42, a stand-in (ADR-6).
"""
