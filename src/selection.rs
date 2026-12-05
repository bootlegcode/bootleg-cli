//! Configuration selection use cases. Prompts are a business port, not API mocks.
use crate::domain::PolicyError;
use bootleg_core::{OrgId, ProjectId, api::Project};

pub struct OrganizationChoice {
    pub id: OrgId,
    pub name: String,
}
/// Return an index in the provided choices, or an error on cancellation.
pub trait ChoicePrompt {
    fn choose(&mut self, prompt: &str, labels: &[String]) -> Result<usize, PolicyError>;
}
pub fn organization(
    choices: &[OrganizationChoice],
    prompt: &mut impl ChoicePrompt,
) -> Result<OrgId, PolicyError> {
    let index = match choices.len() {
        0 => {
            return Err(PolicyError(
                "you do not belong to any eligible organizations",
            ));
        }
        1 => 0,
        _ => prompt.choose(
            "Organization",
            &choices
                .iter()
                .map(|o| format!("{} ({})", o.name, o.id))
                .collect::<Vec<_>>(),
        )?,
    };
    choices
        .get(index)
        .map(|o| o.id.clone())
        .ok_or(PolicyError("invalid organization selection"))
}
fn active_projects<'a>(org: &OrgId, projects: &'a [Project]) -> impl Iterator<Item = &'a Project> {
    projects
        .iter()
        .filter(move |p| p.org_id == *org && p.active)
}

pub fn sole_active_project<'a>(org: &OrgId, projects: &'a [Project]) -> Option<&'a Project> {
    let mut eligible = active_projects(org, projects);
    let first = eligible.next()?;
    eligible.next().is_none().then_some(first)
}

pub fn project(
    org: &OrgId,
    projects: &[Project],
    prompt: &mut impl ChoicePrompt,
) -> Result<ProjectId, PolicyError> {
    let eligible: Vec<_> = active_projects(org, projects).collect();
    match eligible.as_slice() {
        [] => Err(PolicyError(
            "this organization has no active projects; create one with bootleg projects create",
        )),
        [only] => Ok(only.project_id.clone()),
        _ => {
            let index = prompt.choose(
                "Project",
                &eligible
                    .iter()
                    .map(|p| format!("{} ({})", p.name.as_str(), p.project_id))
                    .collect::<Vec<_>>(),
            )?;
            eligible
                .get(index)
                .map(|p| p.project_id.clone())
                .ok_or(PolicyError("invalid project selection"))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bootleg_core::api::{Organization, Page};
    struct Prompt {
        calls: usize,
        selected: Result<usize, &'static str>,
        labels: Vec<String>,
    }
    impl ChoicePrompt for Prompt {
        fn choose(&mut self, _: &str, labels: &[String]) -> Result<usize, PolicyError> {
            self.calls += 1;
            self.labels = labels.to_vec();
            self.selected.map_err(PolicyError)
        }
    }
    fn org() -> OrgId {
        let fixture: Page<Organization> =
            serde_json::from_str(include_str!("../../bootleg-core/fixtures/v1/orgs.json")).unwrap();
        fixture.items[0].org_id.clone()
    }
    #[test]
    fn sole_org_is_automatic_multiple_orgs_prompt_and_empty_fails() {
        let id = org();
        let mut prompt = Prompt {
            calls: 0,
            selected: Ok(1),
            labels: vec![],
        };
        assert!(organization(&[], &mut prompt).is_err());
        let mut choices = vec![OrganizationChoice {
            id: id.clone(),
            name: "One".into(),
        }];
        assert_eq!(organization(&choices, &mut prompt).unwrap(), id);
        assert_eq!(prompt.calls, 0);
        let second = OrgId::new();
        choices.push(OrganizationChoice {
            id: second.clone(),
            name: "Two".into(),
        });
        assert_eq!(organization(&choices, &mut prompt).unwrap(), second);
        assert_eq!(prompt.calls, 1);
        assert!(prompt.labels[1].contains("Two"));
        prompt.selected = Err("selection cancelled");
        assert!(organization(&choices, &mut prompt).is_err());
        prompt.selected = Ok(100);
        assert!(organization(&choices, &mut prompt).is_err());
    }
    #[test]
    fn sole_active_project_is_automatic_and_multiple_projects_prompt() {
        let id = org();
        let mut prompt = Prompt {
            calls: 0,
            selected: Ok(0),
            labels: vec![],
        };
        let make_project = |active| Project {
            project_id: ProjectId::new(),
            org_id: id.clone(),
            name: "Same name".parse().unwrap(),
            url: None,
            active,
            end_to_end_encryption: false,
        };
        let mut projects = vec![make_project(true), make_project(false)];
        assert!(sole_active_project(&id, &projects[1..]).is_none());
        assert_eq!(
            sole_active_project(&id, &projects).unwrap().project_id,
            projects[0].project_id
        );
        assert_eq!(
            project(&id, &projects, &mut prompt).unwrap(),
            projects[0].project_id
        );
        assert_eq!(prompt.calls, 0);

        projects[1].active = true;
        assert!(sole_active_project(&id, &projects).is_none());
        prompt.selected = Ok(1);
        assert_eq!(
            project(&id, &projects, &mut prompt).unwrap(),
            projects[1].project_id
        );
        assert_eq!(prompt.calls, 1);
        assert_ne!(prompt.labels[0], prompt.labels[1]);
        prompt.selected = Err("selection cancelled");
        assert!(project(&id, &projects, &mut prompt).is_err());

        projects[1].org_id = OrgId::new();
        assert_eq!(
            project(&id, &projects, &mut prompt).unwrap(),
            projects[0].project_id
        );
        assert!(project(&id, &[], &mut prompt).is_err());
    }
}
