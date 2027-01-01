#!/usr/bin/env python3
"""GitHub CLI adapter for the track-work skill."""
import json
import subprocess
from typing import Any, Dict, List, Optional

from track_work_core import (
    FieldOption, IssueInfo, IssueRef, Project, ProjectField, ProjectItem,
    TrackWorkError, safe_text,
)

PROJECT_FIELDS_QUERY = """
fields(first:100){nodes{__typename
  ... on ProjectV2FieldCommon{id name dataType}
  ... on ProjectV2SingleSelectField{options{id name}}}}
"""
PROJECT_ITEMS_QUERY = """
items(first:100,after:$after,archivedStates:[ARCHIVED,NOT_ARCHIVED]){
  pageInfo{hasNextPage endCursor}
  nodes{id type isArchived content{__typename
    ... on Issue{id number title url state stateReason closed closedAt
      repository{nameWithOwner}}}
    fieldValues(first:50){nodes{__typename
      ... on ProjectV2ItemFieldSingleSelectValue{name optionId
        field{... on ProjectV2FieldCommon{id name}}}
      ... on ProjectV2ItemFieldTextValue{text
        field{... on ProjectV2FieldCommon{id name}}}}}}}
"""
PROJECT_QUERY = (
    "query($id:ID!,$after:String){node(id:$id){... on ProjectV2{"
    "id number title url public viewerCanUpdate closed " + PROJECT_FIELDS_QUERY
    + "views(first:50){nodes{id number name layout filter "
    "groupByFields(first:20){nodes{__typename ... on ProjectV2FieldCommon{id name dataType}}}}} "
    "workflows(first:50){nodes{id number name enabled}} "
    + PROJECT_ITEMS_QUERY + "}}}"
)
ISSUE_FIELDS = (
    "id number title url state stateReason closed closedAt body "
    "labels(first:100){nodes{name}} "
    "repository{id nameWithOwner isPrivate}"
)


def _error_from_payload(payload: Any) -> tuple:
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list) or not errors:
        return "api_error", "GitHub API returned an error", 4
    first = errors[0] if isinstance(errors[0], dict) else {}
    kind = str(first.get("type") or (first.get("extensions") or {}).get("code") or "")
    message = safe_text(first.get("message") or "GitHub API returned an error")
    lower = f"{message.lower()} {kind.lower()}"
    if "insufficient_scopes" in lower or ("scope" in lower and "token" in lower):
        return "permission_denied", "GitHub token is missing required project permissions", 3
    if "forbidden" in lower or "not authorized" in lower or "resource not accessible" in lower:
        return "permission_denied", "GitHub denied access to the requested resource", 3
    if "not_found" in lower or "could not resolve" in lower or "does not exist" in lower:
        return "not_found", message, 2
    return "api_error", message, 4


class GhClient:
    """GitHub CLI adapter using supported GraphQL APIs."""

    def __init__(self, gh_bin: str = "gh", timeout: int = 60):
        self.gh_bin = gh_bin
        self.timeout = timeout

    def graphql(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        payload = json.dumps({"query": query, "variables": variables})
        result = self._invoke(payload)
        parsed = self._parse_stdout(result.stdout)
        if result.returncode != 0:
            self._raise_cli_error(result, parsed)
        if parsed is None:
            raise TrackWorkError("malformed_response", "GitHub CLI returned malformed JSON", 4)
        if parsed.get("errors"):
            kind, message, code = _error_from_payload(parsed)
            raise TrackWorkError(kind, message, code)
        data = parsed.get("data")
        if not isinstance(data, dict):
            raise TrackWorkError("malformed_response", "GitHub response lacks data", 4)
        return data

    def _invoke(self, payload: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                [self.gh_bin, "api", "graphql", "--input", "-"],
                input=payload, capture_output=True, text=True,
                timeout=self.timeout, check=False,
            )
        except FileNotFoundError:
            raise TrackWorkError("gh_unavailable", "GitHub CLI (gh) is not available", 3) from None
        except subprocess.TimeoutExpired:
            raise TrackWorkError("timeout", "GitHub CLI request timed out", 4) from None
        except OSError:
            raise TrackWorkError("gh_unavailable", "GitHub CLI could not be started", 3) from None

    def _raise_cli_error(self, result: subprocess.CompletedProcess,
                         parsed: Optional[Dict[str, Any]]) -> None:
        if parsed is not None and parsed.get("errors"):
            kind, message, code = _error_from_payload(parsed)
            raise TrackWorkError(kind, message, code)
        stderr = (result.stderr or "").lower()
        scope_tokens = ("insufficient_scopes", "missing required scopes",
                        "required scopes", "insufficient scope", "forbidden", "not authorized")
        if any(token in stderr for token in scope_tokens):
            raise TrackWorkError(
                "permission_denied", "GitHub token is missing required project permissions", 3
            ) from None
        auth_tokens = ("auth login", "not logged into", "authentication")
        if any(token in stderr for token in auth_tokens):
            raise TrackWorkError("authentication_required", "GitHub CLI is not authenticated", 3) from None
        raise TrackWorkError("api_error", f"GitHub CLI failed (exit {result.returncode})", 4) from None

    @staticmethod
    def _parse_stdout(stdout: str) -> Optional[Dict[str, Any]]:
        try:
            value = json.loads(stdout)
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def _owner_projects(self, owner: str, after: Optional[str]) -> Optional[Dict[str, Any]]:
        if owner == "@me":
            query = ("query($after:String){viewer{projectsV2(first:100,after:$after){"
                     "pageInfo{hasNextPage endCursor}nodes{id number title url public closed}}}}")
            data = self.graphql(query, {"after": after})
            return (data.get("viewer") or {}).get("projectsV2")
        query = ("query($login:String!,$after:String){user(login:$login){projectsV2("
                 "first:100,after:$after){pageInfo{hasNextPage endCursor}"
                 "nodes{id number title url public closed}}}}")
        connection = None
        try:
            data = self.graphql(query, {"login": owner, "after": after})
            connection = (data.get("user") or {}).get("projectsV2")
        except TrackWorkError as exc:
            if exc.kind != "not_found":
                raise
        if connection is not None:
            return connection
        query = ("query($login:String!,$after:String){organization(login:$login){projectsV2("
                 "first:100,after:$after){pageInfo{hasNextPage endCursor}"
                 "nodes{id number title url public closed}}}}")
        data = self.graphql(query, {"login": owner, "after": after})
        return (data.get("organization") or {}).get("projectsV2")

    def _viewer_organizations(self) -> List[str]:
        logins: List[str] = []
        after = None
        while True:
            query = ("query($after:String){viewer{organizations(first:100,after:$after){"
                     "pageInfo{hasNextPage endCursor}nodes{login}}}}")
            data = self.graphql(query, {"after": after})
            connection = (data.get("viewer") or {}).get("organizations") or {}
            for node in connection.get("nodes") or []:
                if isinstance(node, dict) and node.get("login"):
                    logins.append(str(node["login"]))
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                break
            after = page.get("endCursor")
            if not after:
                raise TrackWorkError("malformed_response", "Missing organization pagination cursor", 4)
        return logins

    @staticmethod
    def _next_cursor(connection: Dict[str, Any]) -> Optional[str]:
        page = connection.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            return None
        after = page.get("endCursor")
        if not after:
            raise TrackWorkError("malformed_response", "Missing project pagination cursor", 4)
        return after

    def _list_owner_projects(self, login: str, require_owner: bool) -> List[Dict[str, Any]]:
        projects: List[Dict[str, Any]] = []
        after: Optional[str] = None
        while True:
            connection = self._owner_projects(login, after)
            if connection is None:
                if require_owner:
                    raise TrackWorkError(
                        "project_owner_not_found", "Project owner was not found", 2
                    )
                return []
            nodes = connection.get("nodes")
            if not isinstance(nodes, list):
                raise TrackWorkError("malformed_response", "Invalid project list response", 4)
            projects.extend(node for node in nodes if isinstance(node, dict))
            after = self._next_cursor(connection)
            if after is None:
                return projects

    def list_projects(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        owners = [owner] if owner else ["@me", *self._viewer_organizations()]
        projects: List[Dict[str, Any]] = []
        seen = set()
        for login in owners:
            for node in self._list_owner_projects(login, owner is not None):
                project_id = node.get("id")
                if project_id in seen:
                    continue
                seen.add(project_id)
                projects.append(node)
        return projects

    def find_project(self, owner: str, selector_type: str, selector: Any) -> Dict[str, Any]:
        projects: List[Dict[str, Any]] = []
        after = None
        while True:
            connection = self._owner_projects(owner, after)
            if connection is None:
                raise TrackWorkError("not_found", "Project owner was not found", 2)
            nodes = connection.get("nodes")
            if not isinstance(nodes, list):
                raise TrackWorkError("malformed_response", "Invalid project list response", 4)
            projects.extend(item for item in nodes if isinstance(item, dict))
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                break
            after = page.get("endCursor")
            if not after:
                raise TrackWorkError("malformed_response", "Missing project pagination cursor", 4)
        if selector_type == "number":
            matches = [item for item in projects if item.get("number") == selector]
        else:
            matches = [item for item in projects if item.get("title") == selector]
        if not matches:
            raise TrackWorkError("project_not_found", "Configured GitHub Project was not found", 2)
        if len(matches) > 1:
            raise TrackWorkError(
                "project_ambiguous", "Configured GitHub Project title matched multiple projects", 2
            )
        return matches[0]

    def get_project(self, project_id: str) -> Project:
        fields: Dict[str, ProjectField] = {}
        items: List[ProjectItem] = []
        meta: Dict[str, Any] = {}
        views: List[Dict[str, Any]] = []
        workflows: List[Dict[str, Any]] = []
        after = None
        while True:
            data = self.graphql(PROJECT_QUERY, {"id": project_id, "after": after})
            node = data.get("node")
            if not isinstance(node, dict):
                raise TrackWorkError("project_not_found", "Configured GitHub Project was not found", 2)
            if not meta:
                meta, fields, views, workflows = self._parse_project_header(node)
            connection = node.get("items") or {}
            items.extend(self._parse_items(connection.get("nodes")))
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                break
            after = page.get("endCursor")
            if not after:
                raise TrackWorkError("malformed_response", "Missing item pagination cursor", 4)
        if not meta:
            raise TrackWorkError("malformed_response", "Empty project response", 4)
        return Project(fields=fields, items=items, views=views, workflows=workflows, **meta)

    def _parse_project_header(self, node: Dict[str, Any]) -> tuple:
        meta = {
            "id": node.get("id"), "number": node.get("number"),
            "title": node.get("title"), "url": node.get("url"),
            "public": bool(node.get("public")),
            "viewer_can_update": bool(node.get("viewerCanUpdate")),
        }
        fields = self._parse_fields(node.get("fields"))
        views = self._parse_views(node.get("views"))
        workflows = [
            {"id": wf.get("id"), "number": wf.get("number"),
             "name": wf.get("name"), "enabled": bool(wf.get("enabled"))}
            for wf in ((node.get("workflows") or {}).get("nodes") or [])
            if isinstance(wf, dict)
        ]
        return meta, fields, views, workflows

    @staticmethod
    def _parse_fields(raw: Any) -> Dict[str, ProjectField]:
        result: Dict[str, ProjectField] = {}
        nodes = raw.get("nodes") if isinstance(raw, dict) else None
        for node in nodes or []:
            if isinstance(node, dict) and node.get("name"):
                options = [
                    FieldOption(str(opt.get("id")), str(opt.get("name")))
                    for opt in (node.get("options") or [])
                    if isinstance(opt, dict) and opt.get("id") is not None
                    and opt.get("name") is not None
                ]
                result[str(node["name"])] = ProjectField(
                    str(node.get("id")), str(node["name"]),
                    str(node.get("dataType") or ""), options,
                )
        return result

    @staticmethod
    def _parse_views(raw: Any) -> List[Dict[str, Any]]:
        nodes = raw.get("nodes") if isinstance(raw, dict) else None
        views = []
        for view in nodes or []:
            if isinstance(view, dict):
                groups = [
                    node.get("name")
                    for node in (((view.get("groupByFields") or {}).get("nodes")) or [])
                    if isinstance(node, dict)
                ]
                views.append({
                    "id": view.get("id"), "number": view.get("number"),
                    "name": view.get("name"), "layout": view.get("layout"),
                    "filter": view.get("filter"), "group_by": groups,
                })
        return views

    @classmethod
    def _parse_items(cls, nodes: Any) -> List[ProjectItem]:
        return [
            item for item in (cls._parse_item(node) for node in (nodes or []))
            if item is not None
        ]

    @staticmethod
    def _parse_item_values(raw: Any) -> Dict[str, Optional[str]]:
        values: Dict[str, Optional[str]] = {}
        nodes = raw.get("nodes") if isinstance(raw, dict) else None
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            field_node = node.get("field") if isinstance(node.get("field"), dict) else {}
            name = field_node.get("name")
            if not name:
                continue
            typename = node.get("__typename")
            if typename == "ProjectV2ItemFieldSingleSelectValue":
                values[str(name)] = node.get("name")
            elif typename == "ProjectV2ItemFieldTextValue":
                values[str(name)] = node.get("text")
        return values

    @classmethod
    def _parse_item(cls, raw: Any) -> Optional[ProjectItem]:
        if not isinstance(raw, dict):
            return None
        content = raw.get("content") if isinstance(raw.get("content"), dict) else {}
        content_type = str(content.get("__typename") or raw.get("type") or "")
        values = cls._parse_item_values(raw.get("fieldValues"))
        if content_type != "Issue" or not content.get("id"):
            return ProjectItem(
                id=str(raw.get("id")), content_type=content_type, content_id=None,
                issue_url=None, repo=None, state=None, state_reason=None,
                closed_at=None, archived=bool(raw.get("isArchived")), values=values,
            )
        repo = (content.get("repository") or {}).get("nameWithOwner")
        return ProjectItem(
            id=str(raw.get("id")), content_type="ISSUE", content_id=str(content.get("id")),
            issue_url=content.get("url"), repo=repo, state=content.get("state"),
            state_reason=content.get("stateReason"), closed_at=content.get("closedAt"),
            archived=bool(raw.get("isArchived")), values=values,
        )

    def resolve_issues(self, refs: List[IssueRef]) -> Dict[str, IssueInfo]:
        unique = {ref.key: ref for ref in refs}
        resolved: Dict[str, IssueInfo] = {}
        items = list(unique.values())
        for offset in range(0, len(items), 20):
            chunk = items[offset:offset + 20]
            data = self._resolve_chunk(chunk)
            for index, ref in enumerate(chunk):
                resolved[ref.key] = self._parse_resolved_issue(ref, data.get(f"i{index}"))
        return resolved

    def _resolve_chunk(self, chunk: List[IssueRef]) -> Dict[str, Any]:
        variables: Dict[str, Any] = {}
        parts = []
        for index, ref in enumerate(chunk):
            owner, name = ref.repo.split("/", 1)
            variables[f"o{index}"] = owner
            variables[f"r{index}"] = name
            variables[f"n{index}"] = ref.number
            parts.append(
                f"i{index}:repository(owner:$o{index},name:$r{index}){{"
                f"issue(number:$n{index}){{{ISSUE_FIELDS}}}}}"
            )
        header = ",".join(
            f"${key}:{'Int!' if key.startswith('n') else 'String!'}"
            for key in variables
        )
        query = f"query({header}){{{' '.join(parts)}}}"
        return self.graphql(query, variables)

    @staticmethod
    def _parse_resolved_issue(ref: IssueRef, repo_node: Any) -> IssueInfo:
        issue = (repo_node or {}).get("issue") if isinstance(repo_node, dict) else None
        if not isinstance(issue, dict):
            raise TrackWorkError("issue_not_found", f"Issue not found: {ref.key}", 2)
        repository = issue.get("repository") or {}
        if repository.get("nameWithOwner") != ref.repo:
            raise TrackWorkError("malformed_response", "Issue repository mismatch", 4)
        labels = [
            str(node.get("name"))
            for node in ((issue.get("labels") or {}).get("nodes") or [])
            if isinstance(node, dict) and node.get("name")
        ]
        return IssueInfo(
            id=str(issue.get("id")), ref=ref.key, number=ref.number,
            title=str(issue.get("title") or ""), url=str(issue.get("url") or ""),
            state=str(issue.get("state") or ""), state_reason=issue.get("stateReason"),
            closed_at=issue.get("closedAt"), repo=ref.repo,
            repo_id=str(repository.get("id") or ""),
            repo_private=bool(repository.get("isPrivate")),
            body=str(issue.get("body") or ""), labels=labels,
        )

    def get_issue(self, ref: IssueRef) -> IssueInfo:
        return self.resolve_issues([ref])[ref.key]

    def add_item(self, project_id: str, content_id: str) -> str:
        query = ("mutation($projectId:ID!,$contentId:ID!){addProjectV2ItemById(input:{"
                 "projectId:$projectId,contentId:$contentId}){item{id}}}")
        data = self.graphql(query, {"projectId": project_id, "contentId": content_id})
        item_id = (((data.get("addProjectV2ItemById") or {}).get("item") or {}).get("id"))
        if not item_id:
            raise TrackWorkError("malformed_response", "Add item response lacks item ID", 4)
        return str(item_id)

    def set_field(self, project_id: str, item_id: str, field_id: str, value: Dict[str, str]) -> None:
        query = ("mutation($projectId:ID!,$itemId:ID!,$fieldId:ID!,$value:ProjectV2FieldValue!)"
                 "{updateProjectV2ItemFieldValue(input:{projectId:$projectId,itemId:$itemId,"
                 "fieldId:$fieldId,value:$value}){projectV2Item{id}}}")
        data = self.graphql(query, {
            "projectId": project_id, "itemId": item_id,
            "fieldId": field_id, "value": value,
        })
        if not data.get("updateProjectV2ItemFieldValue"):
            raise TrackWorkError("malformed_response", "Update item response is incomplete", 4)

    def archive_item(self, project_id: str, item_id: str) -> None:
        self._item_archive_mutation(
            "archiveProjectV2Item", "archiveProjectV2Item",
            project_id, item_id, "Archive item response is incomplete",
        )

    def unarchive_item(self, project_id: str, item_id: str) -> None:
        self._item_archive_mutation(
            "unarchiveProjectV2Item", "unarchiveProjectV2Item",
            project_id, item_id, "Unarchive item response is incomplete",
        )

    def _item_archive_mutation(self, mutation: str, field: str, project_id: str,
                               item_id: str, error_message: str) -> None:
        query = (f"mutation($projectId:ID!,$itemId:ID!){{{mutation}(input:{{"
                 "projectId:$projectId,itemId:$itemId}){item{id isArchived}}}")
        data = self.graphql(query, {"projectId": project_id, "itemId": item_id})
        if not data.get(field):
            raise TrackWorkError("malformed_response", error_message, 4)

    def ensure_label(self, repo: str, name: str, create: bool) -> Optional[str]:
        owner, repo_name = repo.split("/", 1)
        query = ("query($owner:String!,$name:String!,$label:String!){"
                 "repository(owner:$owner,name:$name){id label(name:$label){id name}}}")
        data = self.graphql(query, {"owner": owner, "name": repo_name, "label": name})
        repository = data.get("repository")
        if not isinstance(repository, dict):
            raise TrackWorkError("repo_not_found", f"Repository not found: {repo}", 2)
        label = repository.get("label")
        if isinstance(label, dict) and label.get("id"):
            return str(label["id"])
        if not create:
            return None
        return self._create_label(str(repository.get("id")), name, owner, repo_name)

    def _create_label(self, repository_id: str, name: str,
                      owner: str, repo_name: str) -> str:
        mutation = ("mutation($input:CreateLabelInput!){createLabel(input:$input){label{id name}}}")
        variables = {"input": {
            "repositoryId": repository_id, "name": name,
            "color": "0E7490", "description": "Tracked by agent work tracking",
        }}
        try:
            data = self.graphql(mutation, variables)
        except TrackWorkError as exc:
            if exc.kind not in ("api_error", "malformed_response", "timeout"):
                raise
            return self._existing_label_after_create_error(owner, repo_name, name)
        label = ((data.get("createLabel") or {}).get("label") or {})
        if not label.get("id"):
            raise TrackWorkError("malformed_response", "Create label response lacks ID", 4)
        return str(label["id"])

    def _existing_label_after_create_error(self, owner: str, repo_name: str,
                                           name: str) -> str:
        query = ("query($owner:String!,$name:String!,$label:String!){"
                 "repository(owner:$owner,name:$name){label(name:$label){id name}}}")
        data = self.graphql(query, {"owner": owner, "name": repo_name, "label": name})
        label = ((data.get("repository") or {}).get("label") or {})
        if label.get("id"):
            return str(label["id"])
        raise TrackWorkError("api_error", "Unable to create tracking label", 4)

    def add_issue_labels(self, issue_id: str, label_ids: List[str]) -> None:
        query = ("mutation($issueId:ID!,$labelIds:[ID!]!){addLabelsToLabelable(input:{"
                 "labelableId:$issueId,labelIds:$labelIds}){labelable{... on Issue{id}}}}")
        data = self.graphql(query, {"issueId": issue_id, "labelIds": label_ids})
        if not data.get("addLabelsToLabelable"):
            raise TrackWorkError("malformed_response", "Add label response is incomplete", 4)

    def update_issue_body(self, issue_id: str, body: str) -> None:
        query = "mutation($issueId:ID!,$body:String!){updateIssue(input:{id:$issueId,body:$body}){issue{id body}}}"
        data = self.graphql(query, {"issueId": issue_id, "body": body})
        if not ((data.get("updateIssue") or {}).get("issue") or {}).get("id"):
            raise TrackWorkError("malformed_response", "Update issue response is incomplete", 4)
