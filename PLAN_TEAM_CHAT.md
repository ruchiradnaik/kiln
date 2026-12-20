# Plan 3: Team chat in the Kiln app

A team with no Slack, Teams or Google Chat (or no right to add a bot there) talks about its projects inside the Kiln desktop app.
Everyone on the team sees the same threads, asks Kiln for work, discusses it with each other and with their twins, and gets one PR,
exactly as they would in Slack. The app looks like the setup wizard. This is the chat side of
[PLAN_MULTIPLAYER.md](PLAN_MULTIPLAYER.md) and the twins of [PLAN_TWIN.md](PLAN_TWIN.md); it adds no new way to build code.

Status: decided 2026-12-20 (see Decisions). C0 and C1 built 2026-12-20, not released; C2-C3 not built.
C1 as built: `hub.py` (the `/c/` API, `HubClient`, `HubAdapter`), `team.py` (people, invites, groups, members, repository
invitations), `kiln team invite|remove`, *Join a team* in the setup window, a group's *people* panel in the chat window. The tables
are `chat_groups`, `chat_members`, `chat_people`, `chat_invites`, `chat_repo_invites`, `chat_sections` and `chat_threads.grp` (named
like the C0 chat tables; `group` is an SQL keyword). A thread with no group is the whole hub's ("Everyone"). Tested: two Kiln app
engines and the hub's `kiln serve` on one machine over loopback, each message seen by the other in under 0.1 s, Kiln answering the
joined person. Not yet tried: two laptops through a tunnel, a real GitHub collaborator invite, Postgres. The workers still use their own
`FACTORY_WORKER_TOKEN` (C2 joins them to the hub token).

## Today

- `local.py` (1.1.0): a chat page that `kiln serve` serves on `127.0.0.1`. One person, one machine, no sign-in.
- The Kiln app (unreleased, on `feat/software-factory`) opens that page in a desktop window of its own and shows *Update now* on
  release notices. It still loads a page from a local HTTP server, and it looks unlike the setup wizard.
- `coordinator.py`: the hub's job queue, claims, audit chain and `say` (it posts to chat for a worker), with one token per person,
  state in Postgres on the hub (M1). Never run on two real machines.
- Slack is the only platform where a twin reads messages that are not addressed to Kiln (proactive pickup, F02).

## What changes

**The chat moves onto the hub.** Threads and messages are rows in the hub's database, next to tasks and claims. The hub's `kiln serve`
reads them as its chat platform (`chat_platform = "kiln"`), so the service, the twins and the pipeline work unchanged: they see a
platform that posts and reads threads, as they see Slack.

**The app talks to the hub, not to a local web server.** The chat window is loaded from a string like the setup window, and its page
calls Python through the web view's bridge. Python holds the person's hub token and makes the HTTPS calls. The token never reaches
the page, and the page that shows agent-written text can do nothing but chat and update.

**Solo is a team of one.** "This computer" runs the same hub inside the person's own `kiln serve`, on SQLite. Same app, same UI, the
same code path; joining a team later points the app at another hub. The local HTTP chat page (`local.py`) goes away.

```
 Alice's Kiln app ──HTTPS + token──┐                    ┌── Alice's worker (her twin builds in her sandbox)
                                   ├─▶ hub: kiln serve ─┤
 Bob's Kiln app ───HTTPS + token───┘   chat + coordinator└── Bob's worker
                                       Postgres: threads, messages, tasks, claims, audit
```

## Design

1. **Chat store.** Tables `threads` (id, title, created_by, created_at) and `messages` (id, thread, author, kind, text, at). `author`
   is a person's login, `kiln`, or `twin:<login>`. `kind` is `text`, `task` (a card for a task's plan, progress or PR) or `notice`
   (a release). Messages are append-only, ordered by id.
2. **Hub API**, next to the coordinator's `/w/` endpoints: `GET /c/threads`, `GET /c/messages?thread=&after=` (long-polls up to 25 s
   when nothing is new, so a reply shows within a second without websockets), `POST /c/post`. Every call carries the person's token;
   the hub stamps the author from the token, never from the request.
3. **Kiln as a platform.** A `HubAdapter` in `kiln serve` turns each new message into a `Message` for `Service.handle` and writes
   Kiln's and the twins' posts back as messages. Every message reaches the service, addressed or not, so twins pick up work here as
   they do on Slack (F02, F31 for free).
4. **Joining a team.** The hub's operator runs `kiln team invite alice@example.com`, which prints a one-time code that expires in a
   day. Alice opens her Kiln app, picks *Join a team*, and enters the hub's address and the code. Her app exchanges the code for her
   token, saved in the 0600 secrets file, and her worker uses the same token. Her login is added to `triggerers` only if the
   operator said so in the invite. `kiln team remove` revokes a token at once.
5. **The UI**, in the setup wizard's design (Geist, mint on dark, the step strip as the thread strip, framed panels, the floating
   bar as the composer):
   - Left: threads, newest first, with unread dots. Right: the thread, with each author named and twins labelled as someone's twin.
   - `@kiln` and `@person` mentions autocomplete. A twin's proposal has *Go* and *Change* buttons (the same as `@kiln go`).
   - Task cards show the stage, the draft PR link and the merge brief; F06 later adds live progress to them.
   - The release notice keeps its *Update now* button.
   - When the window is in the background, a mention of you or a question to you raises a macOS, Windows or Linux notification.
6. **Groups, sections and people.** A *group* is one project: its repositories, its members and its threads. A *section* is a
   folder of groups in the sidebar, like Slack's sections (each person orders their own; sections are not shared). Tables `groups`
   (id, name, repos), `members` (group, login, github, role: owner or member) and `threads.group`.
   - **Adding a person** to a group is an owner's act, from the group's *People* panel: pick someone who has joined the hub, or
     invite a new person (item 4), and choose their role. They see the group's threads from then on, not before they joined.
   - **Repository access comes with the group.** When an owner adds someone, Kiln shows the group's repositories with the access it
     will ask GitHub for, and nothing goes to GitHub until the owner presses *Invite to repositories*. Kiln then sends, per repo,
     `PUT /repos/{owner}/{repo}/collaborators/{github-login}` with `permission: push`, using the token of the hub's operator, who
     must be an admin of the repo. GitHub sends the person an invitation they accept; the panel shows *Invited*, then *Has access*.
     A repo where the operator is not an admin is listed as *Needs an admin*, with the link to send the invitation by hand.
   - **Removing a person** from a group stops their chat at once. Their repository access is removed only when the owner also
     ticks *Remove from repositories* (they may need it for other work), and only for repos Kiln invited them to.
   - **Who they are on GitHub** is read from the person's own `gh` sign-in when they join (`gh api user` on their machine), not
     typed by the owner, so an invitation cannot go to the wrong account by a typo. This is the chat to GitHub identity map (F25).
   - Every add, invite and removal is an audit event with who did it.
7. **Exposure.** The hub needs one HTTPS address every teammate can reach: a Cloudflare tunnel (`tunnel.py`, already supported) or a
   small VM behind a proxy. Plain HTTP is refused unless the address is loopback. Each token gets a rate limit (part of F27).

## Phases

Each phase ends in something a person can use, and each needs the one before it.

### C0. One UI, solo
- The chat window in the setup wizard's design, loaded from a string, talking to its own `kiln serve` through the bridge. The
  thread store moves from the JSONL thread logs to the SQL chat tables (SQLite). `local.py`'s page is removed.
- Done when: a solo user asks for a change in the app, sees Kiln's reply and the draft PR card, and gets a release notice with
  *Update now*, with no local web page.

### C1. A shared hub
- The chat tables and `/c/` API on the hub, `HubAdapter`, invites and `kiln team`, the app's *Join a team*.
- Groups, sections and people (item 6): the sidebar's sections and groups, a group's *People* panel, *Invite to repositories*.
- Done when: two people on two laptops see each other's messages in one thread within a second, and Kiln answers either of them;
  and an owner adds the second person to a group and that person gets GitHub's invitation to its repository.

### C2. Work from the team chat
- A request in a thread becomes a job for the requester's worker on their own laptop (F22); the worker's progress and PR come back
  as task cards in the same thread. Twins listen and propose (F02).
- Done when: Bob asks for a fix in the app, his twin builds it in his sandbox, and Alice sees the plan and the PR in the thread.

### C3. Multiplayer in the team chat
- "@kiln build X with @bob" splits the work between both twins (M2-M4), with their progress in one thread and one co-authored PR.
- Done when: the proof demo below passes.

## The proof demo, with the Kiln app as the chat

Two laptops, one demo repo, one Kiln thread instead of one Slack thread. The hub runs on Alice's laptop behind a Cloudflare tunnel.
Alice and Bob discuss a feature in the thread; each twin builds one piece; one PR comes out with both as co-authors; it is merged; a
log error tied to it disappears (F04). The kill criterion in the feature list still applies: more than about 2 weeks, or more than 2
human interventions, and we fall back to a solo twin plus self-healing from logs.

## Risks

- **Two chat stacks.** Slack, Teams and Google Chat stay; the hub chat is a fourth platform to keep working. It reuses the same
  `Platform` interface, so the pipeline does not grow, but the UI is ours to maintain.
- **The hub is a server on the internet.** Tokens, HTTPS, rate limits and a revoke command are the floor (F27, F28). A laptop hub is
  fine for the demo, not for a team that depends on it.
- **Chat history is the team's data on our database.** It stays on the hub they run; nothing goes to us. Retention needs a setting.
- **Scope.** C0 and C1 are adoption work outside the six "Now" features; C2 and C3 are F22 and F01 themselves. Doing C0 and C1 first
  moves the proof demo off Slack.

## Decisions (2026-12-20)

- TC-Q1. **The demo hub runs on one of the two laptops, behind a Cloudflare tunnel.** A VM waits until a team depends on the hub.
- TC-Q2. **One-time invite codes from the hub's operator.** GitHub sign-in waits for the chat to GitHub identity map (F25).
- TC-Q3. **The Kiln app replaces Slack in the proof demo.** Slack, Teams and Google Chat stay supported.
- TC-Q4. **The local chat page is retired once C0 lands;** `chat_platform = "local"` stays as the name for a solo hub.
- TC-Q5. **History is kept** until a team asks for a retention setting.
- TC-Q6. **Desktop notifications come in C0,** for a mention of you and a question to you.

## Decisions (groups and people, 2026-12-20)

- TC-Q7. **Kiln asks GitHub for `push`** (write), never maintain or admin: each person's own worker pushes its `kiln/<task>`
  branches with their own token.
- TC-Q8. **Removing a person from a group keeps their repository access** unless the owner ticks *Remove from repositories*, and
  then only for the repos Kiln invited them to.
- TC-Q9. **Only a group's owners add and remove people.**
