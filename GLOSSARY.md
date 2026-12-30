# SuperHarry2

SuperHarry2 is a single domain context for managing conversations, local skills, files, and account-scoped activity.

## Chat and models

**Conversation**:
An owner-scoped chat history with its own model selection and saved-memory setting.
_Avoid_: Session, thread

**Chat submission**:
A request to process a user message or scheduled prompt, tracked separately from any **Assistant attempt** to answer it.
_Avoid_: Reply, assistant run

**Assistant attempt**:
One execution of a **Chat submission**. An explicit retry can create another attempt for the submission.
_Avoid_: Submission, conversation

**Assistant response**:
The answer an **Assistant attempt** presents in a **Conversation**. Its rendered view and raw Markdown represent the same answer, separate from reasoning and tool activity.
_Avoid_: Assistant attempt, chat submission

**Saved memory**:
Owner-managed information that can be included in a model request when the **Conversation** has memory enabled.
_Avoid_: Conversation history, conversation summary

**Context compaction**:
Summarization of older conversation turns for future model requests while keeping the original transcript available.
_Avoid_: Message deletion, saved memory

**Model route**:
A selectable destination for inference, expressed as a concrete gateway model or a **Routing alias**.
_Avoid_: Provider account, model availability

**Routing alias**:
A selectable name that represents routing behavior. Free targets the configured free route. Auto can try Free and then the configured local route.
_Avoid_: Concrete model, favorite

**Effective model**:
The concrete model identified by the gateway as having served a request. Its identity can be unknown even when the selected **Model route** is known.
_Avoid_: Selected model, default model

**Model availability**:
The global catalog setting that controls whether a concrete model can be newly selected.
_Avoid_: Provider health, route configuration

**Vision policy**:
Server-side auxiliary inspection settings, including the local model, OCR engine, placement, preparation, active-inspection and idle limits, and remote opt-in destination.
It is independent of Conversation model selection.

**Native vision**:
The chat request path for confirmed image support on every concrete candidate route. Missing metadata or mixed candidate support disables native vision instead of guessing.

**Remote vision destination**:
A concrete OmniRoute route with confirmed vision support that staff explicitly opt into. Free and Auto aliases are prohibited.

**Local vision runtime**:
A separate host llama.cpp process for auxiliary image inspection. It is not a chat route, model fallback or native image input path.

## Skills and files

**Skill operation**
A named action selected within a skill, such as reading or creating a PDF. Each operation has its own input and authorization requirements.

**Conversation workspace**:
Owner-scoped persistent storage for files associated with a Conversation, bounded by conversation and account byte and file-count limits.

**Account workspace usage**:
The combined byte and file counts stored across all Conversation workspaces owned by one account.

**Skill lifecycle**:
The preparation and execution lifecycle of a locally managed skill, including its readiness, eligibility to run, cancellation, and final outcome.
_Avoid_: Skill job, worker state

**Chat processing audit**:
Retention-bounded, sanitized metadata for one chat submission or assistant attempt, including a diagnostic ID and terminal outcome, without conversation content.
_Avoid_: Chat log, conversation audit

**Skill run**:
One invocation of a skill under a specific owner, with its authorized inputs and execution outcome.
_Avoid_: Skill definition, skill preparation

**Input file**:
An uploaded file owned by a user. It can be standalone or associated with a conversation as a **Conversation source**.
_Avoid_: Artifact, skill result

**Conversation attachment**:
An **Input file** linked to a message in a **Conversation**.
_Avoid_: Standalone input, generated file

**Conversation source**:
An **Input file** available to a conversation, either as a **Conversation attachment** or as a direct upload through the Files panel. Direct uploads are part of the approved Files panel design.

**OCR extraction**:
Bounded local text extraction from a saved PNG or JPEG Conversation source in English and Latin American Spanish. It is not triggered by upload alone and never creates a Chat submission. The PaddleOCR runtime identifiers are `en` and `es`; the interface/result language identifier is `es-419`, while the provisioned recognition model is the shared Latin model.

**OCR result**:
An owner and Conversation scoped cached result keyed by source revision, payload SHA-256 identity, operation, engine version, and parameters. It contains text, bounded text blocks and coordinates, confidence when available, status, and sanitized diagnostics. Revision or cache-key changes replace stale pending and terminal rows through the public scheduling seam.

**Skill artifact**:
A file generated by a **Skill run**. Related versions can belong to an **Artifact group**.
_Avoid_: Input file, artifact delivery

**Artifact delivery**:
The publication of a **Skill artifact** for download by the run owner.
_Avoid_: Artifact bytes, upload

**Artifact group**:
A set of related **Skill artifact** versions within one **Conversation**.
_Avoid_: Folder, attachment list

## Audit and browser consent

**Chat processing audit**:
Retention-bounded, sanitized metadata for one **Chat submission** or **Assistant attempt**, including a **Diagnostic ID** and terminal outcome, without conversation content.
_Avoid_: Chat log, conversation audit

**Diagnostic ID**:
A reference that associates a user-visible failure with its sanitized **Chat processing audit** record.
_Avoid_: Error code, conversation ID

**Browser task consent**:
The run owner's permission for one bounded browser task with a specified purpose. An **External action approval** is a separate decision.
_Avoid_: General browser permission

**External action approval**:
The run owner's one-use approval of the exact supported request presented in the browser action review.
_Avoid_: Browser task consent, sign-in handoff

## File conversion

**File retrieval request**:
A request to locate and return an existing file accessible to the requesting account. It can refer to a **File conversion** to identify either the original **Input file** or the resulting **Conversion artifact**.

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
