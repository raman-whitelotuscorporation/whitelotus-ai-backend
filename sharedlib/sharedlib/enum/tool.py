from enum import Enum


class ToolEnum(str, Enum):
    # Core tools
    SEARCH_KNOWLEDGE_BASE = "search_knowledge_base"
    SEND_EMAIL = "send_email"
    DRAFT_EMAIL = "draft_email"
    GENERATE_FLOWCHART = "generate_flowchart"
    GENERATE_IMAGE = "generate_image"
    
    # Email tools
    EMAIL_SEARCH = "email_search"
    EMAIL_GET = "email_get"
    EMAIL_THREAD = "email_thread"
    EMAIL_SEND = "email_send"
    EMAIL_REPLY = "email_reply"
    EMAIL_FORWARD = "email_forward"
    EMAIL_MODIFY_LABELS = "email_modify_labels"
    EMAIL_LIST_LABELS = "email_list_labels"
    EMAIL_STATS = "email_stats"
    
    # Jira tools
    JIRA_SEARCH = "jira_search"
    JIRA_CREATE_ISSUE = "jira_create_issue"
    JIRA_GET_ISSUE = "jira_get_issue"
    JIRA_LIST_PROJECTS = "jira_list_projects"
    JIRA_LIST_ISSUES = "jira_list_issues"
    
    # Slack tools
    SLACK_SEND = "slack_send"
    SLACK_CHANNELS = "slack_channels"
    SLACK_HISTORY = "slack_history"
    
    # Teams tools
    TEAMS_LIST_TEAMS = "teams_list_teams"
    TEAMS_LIST_CHANNELS = "teams_list_channels"
    TEAMS_SEND_MESSAGE = "teams_send_message"
    TEAMS_GET_MESSAGES = "teams_get_messages"
    TEAMS_GET_USER_INFO = "teams_get_user_info"
    TEAMS_LIST_MEMBERS = "teams_list_members"
    TEAMS_SEARCH_MESSAGES = "teams_search_messages"
    
    # Google Drive tools
    GOOGLE_DRIVE_LIST_FILES = "google_drive_list_files"
    GOOGLE_DRIVE_GET_FILE = "google_drive_get_file"
    GOOGLE_DRIVE_SEARCH = "google_drive_search"
    GOOGLE_DRIVE_CREATE_FILE = "google_drive_create_file"
    GOOGLE_DRIVE_UPDATE_FILE = "google_drive_update_file"
    GOOGLE_DRIVE_COPY_FILE = "google_drive_copy_file"
    GOOGLE_DRIVE_MOVE_FILE = "google_drive_move_file"
    GOOGLE_DRIVE_PERMISSIONS = "google_drive_permissions"
    
    # Google Calendar tools
    GOOGLE_CAL_LIST_EVENTS = "google_cal_list_events"
    GOOGLE_CAL_CREATE_EVENT = "google_cal_create_event"
    GOOGLE_CAL_GET_EVENT = "google_cal_get_event"
    GOOGLE_CAL_UPDATE_EVENT = "google_cal_update_event"
    GOOGLE_CAL_DELETE_EVENT = "google_cal_delete_event"
    GOOGLE_CAL_LIST_CALENDARS = "google_cal_list_calendars"
    
    NONE = "none"