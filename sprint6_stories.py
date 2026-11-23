"""
Sprint 6 user stories for the SDU Help Desk Bot.
Aligned with the master Google Sheet (gid=1748034197).
Run: python3 build_story_xlsx.py sprint6_stories.py Sprint6_UserStories.xlsx
"""

STORIES = [
    {
        "id": "US-11",
        "title": "Knowledge Base Maintenance",
        "story_text": (
            "Knowledge Base Maintenance: As an Advisor, I want to update "
            "FAQ documents and university regulations directly in the "
            "knowledge base, so that the AI's answers stay up-to-date "
            "without modifying code."
        ),
        "stakeholders": "Advisor (Staff)",
        "responsibilities": [
            "Allow an authorized advisor to edit existing FAQ documents in the knowledge_base/ folder through a simple interface.",
            "Allow an authorized advisor to add new FAQ documents or university regulation files to the knowledge base.",
            "Persist KB edits so they take effect immediately without requiring a code change or redeploy.",
            "Restrict KB write access to the authorized advisor account(s) configured for the service.",
            "Keep all KB documents as markdown files with YAML front-matter, consistent with the existing knowledge_base/ structure.",
        ],
        "constraints": [
            "KB edits must not require modifying bot source code or redeploying the service.",
            "Only the authorized advisor may write to the knowledge base; students cannot edit KB documents.",
            "KB edits must follow the same markdown + YAML front-matter format as existing documents.",
            "A failed KB edit must not break the bot's ability to answer from the existing (unmodified) knowledge base.",
        ],
        "tags": "Volatility = High, Priority = High, Effort = LCHV (3/10), Sprint = 6",
        "test_scripts": [
            "System: (Pass) Advisor updates an existing FAQ answer and the bot returns the updated answer on the next matching student query.",
            "System: (Pass) Advisor adds a new FAQ document and the bot answers from it without a redeploy.",
            "System: (Fail) Student attempts to edit a KB document and the edit is rejected with an access-restricted response.",
            "System: (Deferred) Bulk import of FAQ documents from an external spreadsheet or portal.",
        ],
        "maintenance": [
            "Task: Configure authorized advisor account(s) with KB write access.",
            "Task: Add KB edit entry point in the advisor workflow (e.g. a /kb-edit command or Drive-linked editor).",
            "Task: Verify edited KB documents parse correctly with YAML front-matter before serving answers from them.",
        ],
        "scenarios": [
            {
                "name": "Advisor edits an existing FAQ document",
                "steps": [
                    ("Given", "An FAQ document exists in knowledge_base/ with an answer that needs correction."),
                    ("When", "An authorized advisor edits the document and saves the change."),
                    ("Then", "The bot answers the next matching student query using the updated document content."),
                ],
            },
            {
                "name": "Advisor adds a new FAQ document",
                "steps": [
                    ("Given", "No KB document currently covers a recurring student question topic."),
                    ("When", "An authorized advisor creates a new markdown file in knowledge_base/ for that topic."),
                    ("Then", "The bot answers questions on that topic from the new document without a service redeploy."),
                ],
            },
            {
                "name": "Student cannot edit KB documents",
                "steps": [
                    ("Given", "A student attempts to submit a KB edit through the bot."),
                    ("When", "The bot receives the edit request from a non-advisor chat."),
                    ("Then", "The bot rejects the request with an access-restricted response."),
                ],
            },
        ],
        "rules": [
            "KB write access is restricted to authorized advisor accounts only.",
            "KB edits must not require code changes or service redeploys.",
            "All KB documents must remain in markdown + YAML front-matter format.",
            "A failed KB edit must leave the existing knowledge base intact and the bot must continue answering from it.",
        ],
    },
    {
        "id": "US-12",
        "title": "Student Feedback & Rating",
        "story_text": (
            "Student Feedback & Rating: As a Student, I want to rate the "
            "bot's answers (e.g., thumbs up/down or /rate command), so that "
            "the help desk team can evaluate response accuracy."
        ),
        "stakeholders": "Student, Help Desk Team",
        "responsibilities": [
            "Allow a student to rate any bot answer as helpful or not helpful (thumbs up/down).",
            "Provide a /rate command for students to submit a rating for the most recent answer.",
            "Store each rating with the associated question, answer, student identifier, and timestamp.",
            "Aggregate ratings so the help desk team can review response accuracy trends.",
            "Prevent duplicate ratings for the same question-answer pair from the same student.",
        ],
        "constraints": [
            "Ratings must be stored persistently (Neon/Postgres when configured, file fallback otherwise).",
            "A student may submit only one rating per question-answer pair.",
            "Ratings must not expose student PII beyond what is already stored for the chat session.",
            "The rating flow must not interfere with normal question answering.",
        ],
        "tags": "Volatility = Medium, Priority = Medium, Effort = LCLV (2/10), Sprint = 6",
        "test_scripts": [
            "System: (Pass) Student rates a bot answer with thumbs up and the rating is stored.",
            "System: (Pass) Student rates a bot answer with thumbs down and the rating is stored.",
            "System: (Fail) Student attempts to rate the same answer twice and the second rating is rejected.",
            "System: (Deferred) Help desk team can export aggregated rating statistics for review.",
        ],
        "maintenance": [
            "Task: Add /rate command handler to the Telegram webhook service.",
            "Task: Configure persistent storage for rating records (Neon/Postgres or JSON fallback).",
            "Task: Build a simple help-desk view for aggregated rating statistics.",
        ],
        "scenarios": [
            {
                "name": "Student rates a bot answer as helpful",
                "steps": [
                    ("Given", "The bot has just answered a student's question."),
                    ("When", "The student sends a thumbs-up rating (or /rate up) for that answer."),
                    ("Then", "The rating is stored and the student receives a confirmation."),
                ],
            },
            {
                "name": "Student rates a bot answer as not helpful",
                "steps": [
                    ("Given", "The bot has just answered a student's question."),
                    ("When", "The student sends a thumbs-down rating (or /rate down) for that answer."),
                    ("Then", "The rating is stored and the help desk team can see the negative feedback."),
                ],
            },
            {
                "name": "Duplicate rating is rejected",
                "steps": [
                    ("Given", "A student has already rated a specific question-answer pair."),
                    ("When", "The student attempts to rate the same pair again."),
                    ("Then", "The second rating is not stored and the student is informed they already rated it."),
                ],
            },
        ],
        "rules": [
            "A student may submit only one rating per question-answer pair.",
            "Ratings must be stored persistently and associated with the question, answer, student, and timestamp.",
            "Ratings must not expose student PII beyond existing chat-session data.",
            "The rating flow must not block or delay normal question answering.",
        ],
    },
]
