//! Plan every target from a single verified source capture before mutating any of them.
use crate::{
    http::{ApiClient, Failure},
    preview::{self, Code},
    preview_application::{INVOCATION_TIMEOUT, MAX_DISCOVERY_PAGES, SourceCapture},
    preview_capture::Capture,
};
use bootleg_core::{
    ContainerId, ProjectId,
    api::{ContainerSnapshot, InstancesResponse},
    protocol::PresenceStatus,
    sync::{MAX_UPLOAD_BYTES, OverlayUpload, Receipt, ReceiptStatus, valid_changes},
};
use serde::Serialize;
use std::{
    collections::{BTreeMap, HashSet},
    error::Error,
    path::Path,
    time::Instant,
};

#[derive(Serialize)]
pub struct TargetResult {
    container_id: ContainerId,
    #[serde(flatten)]
    outcome: Outcome,
}
#[derive(Serialize)]
#[serde(untagged)]
enum Outcome {
    Receipt(Receipt),
    Error {
        status: &'static str,
        error: serde_json::Value,
    },
}
impl TargetResult {
    pub fn applied(&self) -> bool {
        matches!(&self.outcome, Outcome::Receipt(r) if r.status == ReceiptStatus::Applied)
    }
}

pub fn sync(
    api: &ApiClient,
    project: &ProjectId,
    config: &Path,
) -> Result<Vec<TargetResult>, Box<dyn Error>> {
    let deadline = Instant::now() + INVOCATION_TIMEOUT;
    let path = format!("projects/{project}/sync-targets");
    let mut query = vec![("limit".into(), "200".into())];
    let mut cursors = HashSet::new();
    let mut targets = BTreeMap::<String, ContainerSnapshot>::new();
    loop {
        if cursors.len() >= MAX_DISCOVERY_PAGES || Instant::now() >= deadline {
            return Err("sync target discovery exceeded its limits".into());
        }
        let page: InstancesResponse = api.get(&path, &query)?;
        for target in page.items {
            if &target.project_id != project
                || target.presence != PresenceStatus::Connected
                || targets
                    .insert(target.container_id.to_string(), target)
                    .is_some()
            {
                return Err("inconsistent sync target discovery; retry before uploading".into());
            }
            if targets.len() > preview::MAX_TARGETS {
                return Err("too many connected sync targets".into());
            }
        }
        let Some(cursor) = page.next_cursor else {
            break;
        };
        if !cursors.insert(cursor.as_str().to_owned()) {
            return Err("repeated sync target discovery cursor".into());
        }
        query.truncate(1);
        query.push(("cursor".into(), cursor.as_str().into()));
    }
    if targets.is_empty() {
        return Err("no connected repository-sync targets; check the project, web version, and Smuggler sync configuration".into());
    }
    let mut baselines = BTreeMap::new();
    for target in targets.values() {
        let Some(commit) = target
            .build_commit
            .as_ref()
            .filter(|_| target.build_dirty == Some(false))
        else {
            return Err(format!(
                "{} has no clean reported build commit; deploy a clean build",
                target.container_id
            )
            .into());
        };
        baselines.insert(commit.as_str(), commit.clone());
    }
    let capture_error = |code: Code| {
        match code {
        Code::UnsafeHistory | Code::MissingObject => format!(
            "{} Fetch the build history or deploy a fresh build from this branch.",
            code.message()
        ),
        Code::LimitExceeded => "Repository capture or payload exceeds a sync safety limit (64 changes and 12 KiB encoded per target).".to_owned(),
        _ => code.message().to_owned(),
    }
    };
    let snapshot = Capture::new(std::env::current_dir()?, "/usr/bin/git".into())
        .map_err(capture_error)?
        .for_sync(config.canonicalize().unwrap_or_else(|_| config.to_owned()))
        .capture(&baselines.into_values().collect::<Vec<_>>(), deadline)
        .map_err(capture_error)?;
    let plans = targets
        .values()
        .map(|target| {
            let build_commit = target.build_commit.as_ref().expect("validated baseline");
            let changes = &snapshot.uploads[build_commit.as_str()];
            let upload = OverlayUpload {
                smuggler_session_id: &target.smuggler_session_id,
                build_commit,
                changes,
            };
            if (!changes.is_empty() && !valid_changes(changes))
                || serde_json::to_vec(&upload)?.len() > MAX_UPLOAD_BYTES
            {
                return Err(format!(
                    "{}: generated change set exceeds sync limits or uses unsupported paths",
                    target.container_id
                )
                .into());
            }
            Ok((&target.container_id, upload))
        })
        .collect::<Result<Vec<_>, Box<dyn Error>>>()?;
    Ok(plans
        .into_iter()
        .map(|(container_id, upload)| {
            let outcome = match api.sync(project, container_id, &upload) {
                Ok(receipt) => Outcome::Receipt(receipt),
                Err(error) => Outcome::Error {
                    status: if matches!(&error, Failure::Server(_)) {
                        "not_dispatched"
                    } else {
                        "unknown"
                    },
                    error: error.json()["error"].clone(),
                },
            };
            TargetResult {
                container_id: container_id.clone(),
                outcome,
            }
        })
        .collect())
}
