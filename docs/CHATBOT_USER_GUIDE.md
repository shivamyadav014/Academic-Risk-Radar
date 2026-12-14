# Academic Assistant User Guide

## Open the assistant

Sign in to Academic Risk Radar with a Student, Mentor, Instructor, HoD, Dean,
or System Administrator account. Use the **Academic assistant** control at the
bottom-right of the workspace. The widget is available across pages using the
shared application layout.

Type a question and press **Enter** to send; use **Shift+Enter** for a new
line. Role-specific suggested questions are available above the input. **New
chat** starts a separate conversation, **History** opens your saved
conversations, and **Clear** deletes the selected conversation and its
messages. The **Retry last message** control appears when a provider request
fails.

## What you can ask

- **Students:** ask about your own attendance, assessments, assignments, LMS
  activity, latest risk band, and recorded ranked factors.
- **Mentors:** ask about your assigned support queue, alerts, or an assigned
  mentee's academic/support summary.
- **Instructors:** ask about sections you teach and permitted student
  summaries from those sections. Include a course code only for a section
  assigned to you.
- **HoD:** ask for aggregate support and alert information for your own
  department.
- **Dean:** ask for institution-level aggregate indicators and alert counts;
  individual student requests are not supported.
- **System Administrators:** ask about import batch status and active risk-model
  configuration counts. The assistant does not provide raw student academic
  data.

The assistant reads the existing risk snapshot and ranked factors. It does not
recalculate a risk score, edit records, acknowledge alerts, or record
interventions. Confirm important conclusions in the source screens and make
support decisions through the normal human workflows.

## Privacy and availability

Do not include secrets or unnecessary personal details in a message. The
server scopes academic data before constructing context, redacts common
identifiers before an external request, and keeps each conversation private to
its authenticated owner. If an OpenAI key is not configured, the assistant
provides a local evidence summary; provider errors display a retry option.
Conversation history is automatically deleted after the configured retention
period (90 days by default). You can also clear a conversation at any time.
