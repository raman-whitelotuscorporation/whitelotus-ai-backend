from enum import Enum


class IntentEnum(str, Enum):
    GENERAL_QA = "general_qa"
    SEARCH_KNOWLEDGE = "search_knowledge_base"
    SEND_EMAIL = "send_email"
    DRAFT_EMAIL = "draft_email"
    GENERATE_FLOWCHART = "generate_flowchart"
    GENERATE_IMAGE = "generate_image"
    PLUGIN_MENTION = "plugin_mention"
    UNKNOWN = "unknown"
