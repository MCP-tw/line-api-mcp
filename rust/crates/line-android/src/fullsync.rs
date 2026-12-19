use std::collections::BTreeSet;

pub const DEFAULT_MAX_RETRIES: u32 = 10;
pub const SYNC_REASON_FULL_SYNC: i32 = 4;
pub const NOT_AVAILABLE_API: i64 = 117;
pub const MUST_REFRESH_V3_TOKEN: i64 = 119;
pub const INVALID_LENGTH: i64 = 6;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SyncResult {
    Success,
    Degraded,
    Retryable,
    Critical,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum SyncCategory {
    Profile,
    ExtendedProfile,
    Settings,
    GeneralStorageSettings,
    Contact,
    Group,
    Message,
    Announcement,
    ChatRoomBgm,
    ReadCount,
    LypPremiumUserStatus,
    AiAssistantSubscriptionStatus,
    AiSubscriptionStatus,
    MultiProfile,
    PremiumBackupStatus,
    MessageRequestBox,
    Gcs,
    ScheduledMessage,
}

impl SyncCategory {
    pub const ALL: &'static [SyncCategory] = &[
        Self::Profile,
        Self::ExtendedProfile,
        Self::Settings,
        Self::GeneralStorageSettings,
        Self::Contact,
        Self::Group,
        Self::Message,
        Self::Announcement,
        Self::ChatRoomBgm,
        Self::ReadCount,
        Self::LypPremiumUserStatus,
        Self::AiAssistantSubscriptionStatus,
        Self::AiSubscriptionStatus,
        Self::MultiProfile,
        Self::PremiumBackupStatus,
        Self::MessageRequestBox,
        Self::Gcs,
        Self::ScheduledMessage,
    ];

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Profile => "profile",
            Self::ExtendedProfile => "extended_profile",
            Self::Settings => "settings",
            Self::GeneralStorageSettings => "general_storage_settings",
            Self::Contact => "contact",
            Self::Group => "group",
            Self::Message => "message",
            Self::Announcement => "announcement",
            Self::ChatRoomBgm => "chat_room_bgm",
            Self::ReadCount => "read_count",
            Self::LypPremiumUserStatus => "lyp_premium_user_status",
            Self::AiAssistantSubscriptionStatus => "ai_assistant_subscription_status",
            Self::AiSubscriptionStatus => "ai_subscription_status",
            Self::MultiProfile => "multi_profile",
            Self::PremiumBackupStatus => "premium_backup_status",
            Self::MessageRequestBox => "message_request_box",
            Self::Gcs => "gcs",
            Self::ScheduledMessage => "scheduled_message",
        }
    }
}

pub fn classify_error(code: Option<i64>, is_io: bool) -> SyncResult {
    if code == Some(NOT_AVAILABLE_API) {
        SyncResult::Degraded
    } else if is_io || code == Some(MUST_REFRESH_V3_TOKEN) {
        SyncResult::Retryable
    } else {
        SyncResult::Critical
    }
}

#[derive(Debug, Clone)]
pub struct FullSyncState {
    pub target_revision: i64,
    pub max_retries: u32,
    pending: BTreeSet<SyncCategory>,
    completed: BTreeSet<SyncCategory>,
    retries: u32,
}

impl FullSyncState {
    pub fn start(target_revision: i64, max_retries: u32) -> Self {
        let mut pending = BTreeSet::new();
        for &cat in SyncCategory::ALL {
            pending.insert(cat);
        }
        Self {
            target_revision,
            max_retries,
            pending,
            completed: BTreeSet::new(),
            retries: 0,
        }
    }

    pub fn mark_done(&mut self, category: SyncCategory) {
        self.pending.remove(&category);
        self.completed.insert(category);
    }

    pub fn is_done(&self) -> bool {
        self.pending.is_empty()
    }

    pub fn remaining(&self) -> Vec<&'static str> {
        self.pending.iter().map(|c| c.as_str()).collect()
    }

    pub fn record_retry(&mut self) -> bool {
        self.retries += 1;
        self.retries <= self.max_retries
    }

    pub fn shrink_batch(current: usize) -> usize {
        if current <= 1 {
            1
        } else {
            current / 2
        }
    }

    pub fn is_category_ready(&self, category: SyncCategory) -> bool {
        self.completed.contains(&category)
    }
}

pub fn run_full_sync<F>(state: &mut FullSyncState, mut runner: F) -> Result<i64, SyncCategory>
where
    F: FnMut(SyncCategory) -> SyncResult,
{
    for &cat in SyncCategory::ALL {
        if state.is_category_ready(cat) {
            continue;
        }
        loop {
            match runner(cat) {
                SyncResult::Success | SyncResult::Degraded => {
                    state.mark_done(cat);
                    break;
                }
                SyncResult::Retryable => {
                    if !state.record_retry() {
                        return Err(cat);
                    }
                }
                SyncResult::Critical => {
                    return Err(cat);
                }
            }
        }
    }
    Ok(state.target_revision)
}
