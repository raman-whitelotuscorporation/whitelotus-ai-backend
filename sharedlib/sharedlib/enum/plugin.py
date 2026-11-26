from enum import Enum


class PluginEnum(str, Enum):
    EMAIL = "email"
    JIRA = "jira"
    SLACK = "slack"
    TEAMS = "teams"
    GOOGLE_DRIVE = "google_drive"
    GOOGLE_CAL = "google_cal"