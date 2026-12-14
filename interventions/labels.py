TYPE_LABELS = {
    "mentoring": "Mentoring session",
    "attendance_support": "Attendance support",
    "academic_counselling": "Academic counselling",
    "assignment_support": "Assignment support",
    "study_planning": "Study planning",
    "personal_guidance": "Personal guidance",
    "resource_recommendation": "Resource recommendation",
    "other": "Other",
}


def type_label(action_type: str) -> str:
    key = str(action_type or "")
    return TYPE_LABELS.get(key, key.replace("_", " ").strip().capitalize() or "Other")
