import enum


class UserPlan(str, enum.Enum):
    free = "free"
    premium = "premium"


class RemotePreference(str, enum.Enum):
    remote_only = "remote_only"
    hybrid = "hybrid"
    onsite = "onsite"
    any = "any"


class MatchFeedback(str, enum.Enum):
    thumbs_up = "thumbs_up"
    thumbs_down = "thumbs_down"
    applied = "applied"
    dismissed = "dismissed"


class NotifyFrequency(str, enum.Enum):
    realtime = "realtime"
    daily = "daily"
    weekly = "weekly"
