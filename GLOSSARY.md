# SuperHarry2

SuperHarry2 is a single domain context for managing conversations, local skills, files, and account-scoped activity.

## Language

**Skill lifecycle**:
The preparation and execution lifecycle of a locally managed skill, including its readiness, eligibility to run, cancellation, and final outcome.
_Avoid_: Skill job, worker state

**Chat processing audit**:
Retention-bounded, sanitized metadata for one chat submission or assistant attempt, including a diagnostic ID and terminal outcome, without conversation content.
_Avoid_: Chat log, conversation audit

## File conversion

**File conversion**:
A user-requested transformation of a selected file from a supported input format to a supported output format.
_Avoid_: File transformation, document processing

**Office document**:
A DOCX, XLSX, PPTX, ODT, ODS, or ODP file supported as the source of an office-to-PDF **File conversion**.
_Avoid_: Office file, productivity document

**Text PDF**:
A PDF whose content is selectable text and whose PDF-to-DOCX conversion produces editable text without promising exact layout fidelity.
_Avoid_: Native PDF, digital PDF

**Scanned PDF**:
A PDF containing at least one scanned page. Its PDF-to-DOCX result contains a page image for every page and does not contain OCR-derived editable text.
_Avoid_: Image-only PDF, scanned document

**Protected PDF**:
An encrypted or password-protected PDF that is unsupported by **File conversion**.
_Avoid_: Locked PDF, secured PDF

**Conversion artifact**:
The owner-scoped downloadable file produced by a successful **File conversion**. The selected original file remains unchanged.
_Avoid_: Converted file, conversion result
