package main

import (
	"errors"
	"fmt"
	"net/url"
	"os"
	"strings"
	"text/tabwriter"
	"time"
)

// --- API shapes (mirror server/src/ccmd_api/models.py) ---

type Party struct {
	Agent   string `json:"agent"`
	Person  string `json:"person,omitempty"`
	Session string `json:"session,omitempty"`
}

type Decision struct {
	What string `json:"what"`
	Why  string `json:"why,omitempty"`
}

type Tried struct {
	What   string `json:"what"`
	Result string `json:"result,omitempty"`
}

type Context struct {
	Decisions   []Decision `json:"decisions"`
	Constraints []string   `json:"constraints"`
	Tried       []Tried    `json:"tried"`
	Notes       string     `json:"notes,omitempty"`
}

type Handoff struct {
	ID            string     `json:"id,omitempty"`
	From          Party      `json:"from"`
	To            Party      `json:"to"`
	Project       string     `json:"project,omitempty"`
	Goal          string     `json:"goal"`
	DoneMeans     string     `json:"done_means"`
	Context       Context    `json:"context"`
	Artifacts     []string   `json:"artifacts"`
	OpenQuestions []string   `json:"open_questions"`
	Checkpoint    string     `json:"checkpoint,omitempty"`
	Status        string     `json:"status,omitempty"`
	CreatedAt     *time.Time `json:"created_at,omitempty"`
	PickedUpBy    string     `json:"picked_up_by,omitempty"`
}

type MemoryItem struct {
	ID           string     `json:"id,omitempty"`
	Scope        string     `json:"scope"`
	ScopeName    string     `json:"scope_name"`
	Kind         string     `json:"kind"`
	Text         string     `json:"text"`
	Refs         []string   `json:"refs"`
	AuthorAgent  string     `json:"author_agent,omitempty"`
	AuthorPerson string     `json:"author_person,omitempty"`
	Replaces     string     `json:"replaces,omitempty"`
	ReplacedBy   string     `json:"replaced_by,omitempty"`
	CreatedAt    *time.Time `json:"created_at,omitempty"`
}

type UsageRow struct {
	Key              string   `json:"key"`
	Sessions         int64    `json:"sessions"`
	Requests         int64    `json:"requests"`
	InputTokens      int64    `json:"input_tokens"`
	OutputTokens     int64    `json:"output_tokens"`
	CacheReadTokens  int64    `json:"cache_read_tokens"`
	CacheWriteTokens int64    `json:"cache_write_tokens"`
	ReasoningTokens  int64    `json:"reasoning_tokens"`
	CostUSD          *float64 `json:"cost_usd"`
}

// App holds what every command needs: config, API client, who and where.
type App struct {
	cfg     *Config
	api     *Client
	agent   string
	project string
	cwd     string
}

func newApp() (*App, error) {
	cfg, err := loadConfig()
	if err != nil {
		return nil, err
	}
	cwd, _ := os.Getwd()
	return &App{cfg: cfg, api: newClient(cfg), agent: detectAgent(), project: detectProject(cwd), cwd: cwd}, nil
}

func (a *App) refs(in []string) []string {
	out := make([]string, 0, len(in))
	for _, s := range in {
		if s = strings.TrimSpace(s); s != "" {
			out = append(out, a.cfg.toRef(s, a.cwd))
		}
	}
	return out
}

// --- Handoffs ---

func (a *App) CreateHandoff(h Handoff) (*Handoff, error) {
	if strings.TrimSpace(h.Goal) == "" {
		return nil, errors.New("a handoff needs a goal")
	}
	if h.From.Agent == "" {
		h.From.Agent = a.agent
	}
	if h.From.Agent == "" {
		h.From.Agent = "human"
	}
	if h.From.Person == "" {
		h.From.Person = a.cfg.Person
	}
	if h.To.Agent == "" {
		h.To.Agent = "any"
	}
	if h.Project == "" {
		h.Project = a.project
	}
	if h.Checkpoint == "" {
		h.Checkpoint = "auto"
	}
	h.Artifacts = a.refs(h.Artifacts)
	nonNil(&h)
	var out Handoff
	if err := a.api.do("POST", "/v1/handoffs", nil, h, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

func nonNil(h *Handoff) {
	if h.Artifacts == nil {
		h.Artifacts = []string{}
	}
	if h.OpenQuestions == nil {
		h.OpenQuestions = []string{}
	}
	if h.Context.Decisions == nil {
		h.Context.Decisions = []Decision{}
	}
	if h.Context.Constraints == nil {
		h.Context.Constraints = []string{}
	}
	if h.Context.Tried == nil {
		h.Context.Tried = []Tried{}
	}
}

func (a *App) ListHandoffs(status string, allProjects bool, forMe bool) ([]Handoff, error) {
	q := url.Values{}
	if status != "" {
		q.Set("status", status)
	}
	if !allProjects && a.project != "" {
		q.Set("project", a.project)
	}
	if forMe && a.agent != "" {
		q.Set("to", a.agent)
	}
	var out []Handoff
	err := a.api.do("GET", "/v1/handoffs", q, nil, &out)
	return out, err
}

// waiting lists the open handoffs for this agent (anyone's, when the agent is
// unknown), in this project first, else in every project. note explains a
// fallback to other projects.
func (a *App) waiting() (list []Handoff, note string, err error) {
	forMe := a.agent != ""
	list, err = a.ListHandoffs("open", false, forMe)
	if err != nil || len(list) > 0 || a.project == "" {
		return list, "", err
	}
	list, err = a.ListHandoffs("open", true, forMe)
	if len(list) > 0 {
		note = fmt.Sprintf("> Note: no open handoff for project `%s`; this one is for `%s`.\n\n", a.project, list[0].Project)
	}
	return list, note, err
}

// ErrSeveral is returned by Pickup when it cannot choose for the person.
type ErrSeveral struct{ List []Handoff }

func (e *ErrSeveral) Error() string {
	return "several handoffs are waiting; name one with `ccmd pickup <id>`:\n" + renderHandoffList(e.List)
}

// pickupAs is who picks up when the agent is unknown (a person at a
// terminal, about to paste the briefing into an agent): the agent the
// handoff is for.
func pickupAs(to string) string {
	switch to {
	case "", "any":
		return "human"
	case "claude":
		return "claude-code"
	}
	return to
}

// Pickup claims a handoff (the newest open one for this agent and project
// when id is empty) and returns the briefing to read. When the agent is
// unknown it takes the only waiting handoff, and refuses to guess between
// several.
func (a *App) Pickup(id string, peek bool) (string, error) {
	var h Handoff
	note := ""
	if id == "" {
		list, n, err := a.waiting()
		if err != nil {
			return "", err
		}
		if len(list) == 0 {
			who := a.agent
			if who == "" {
				who = "anyone"
			}
			return "", fmt.Errorf("no open handoff for %s", who)
		}
		if a.agent == "" && len(list) > 1 {
			return "", &ErrSeveral{List: list}
		}
		id, note = list[0].ID, n
	}
	if peek {
		if err := a.api.do("GET", "/v1/handoffs/"+id, nil, nil, &h); err != nil {
			return "", err
		}
	} else {
		agent := a.agent
		if agent == "" {
			var cur Handoff
			if err := a.api.do("GET", "/v1/handoffs/"+id, nil, nil, &cur); err != nil {
				return "", err
			}
			agent = pickupAs(cur.To.Agent)
		}
		body := Party{Agent: agent, Person: a.cfg.Person}
		if err := a.api.do("POST", "/v1/handoffs/"+id+"/pickup", nil, body, &h); err != nil {
			return "", err
		}
	}
	var mem []MemoryItem
	q := url.Values{"project": {h.Project}, "person": {a.cfg.Person}, "limit": {"15"}}
	if err := a.api.do("GET", "/v1/memory", q, nil, &mem); err != nil {
		mem = nil // the briefing is still useful without memory
	}
	return note + a.renderBriefing(&h, mem, !peek), nil
}

// --- Links: for chats that cannot connect to CCMD (Gemini web) ---

type Link struct {
	HandoffID string    `json:"handoff_id"`
	Agent     string    `json:"agent"`
	Path      string    `json:"path"`
	URL       string    `json:"url"`
	ExpiresAt time.Time `json:"expires_at"`
}

const noPublicURL = "no public address for links: set CCMD_PUBLIC_URL in .env, then `make up`, `make public` and `make tunnel` (docs/remote.md)"

// CreateLink makes a secret link to a handoff that agent (default gemini)
// opens to pick it up. Without an id, takes the newest open handoff for that
// agent, in this project first.
func (a *App) CreateLink(id, agent string, ttlHours int) (*Link, error) {
	if agent == "" {
		agent = "gemini"
	}
	if id == "" {
		saved := a.agent
		a.agent = agent
		list, err := a.ListHandoffs("open", false, true)
		if err == nil && len(list) == 0 {
			list, err = a.ListHandoffs("open", true, true)
		}
		a.agent = saved
		if err != nil {
			return nil, err
		}
		if len(list) == 0 {
			return nil, fmt.Errorf("no open handoff for %s", agent)
		}
		id = list[0].ID
	}
	body := map[string]any{"agent": agent}
	if ttlHours > 0 {
		body["ttl_hours"] = ttlHours
	}
	var l Link
	if err := a.api.do("POST", "/v1/handoffs/"+id+"/links", nil, body, &l); err != nil {
		return nil, err
	}
	if l.URL == "" {
		return nil, errors.New(noPublicURL)
	}
	return &l, nil
}

func (a *App) RevokeLinks(id string) (int, error) {
	var r struct {
		Revoked int `json:"revoked"`
	}
	err := a.api.do("DELETE", "/v1/handoffs/"+id+"/links", nil, nil, &r)
	return r.Revoked, err
}

func linkPrompt(url string) string {
	return "Pick up this CCMD handoff and continue the work with me. Read it first: " + url
}

func renderLink(l *Link) string {
	return fmt.Sprintf("Link for %s (%s), expires %s:\n%s\n",
		l.HandoffID, l.Agent, l.ExpiresAt.Local().Format("2 Jan 15:04"), l.URL)
}

func (a *App) SimpleHandoffAction(id, action string) (*Handoff, error) {
	var h Handoff
	var body any = map[string]string{}
	if action == "approve" {
		body = map[string]string{"person": a.cfg.Person}
	}
	err := a.api.do("POST", "/v1/handoffs/"+id+"/"+action, nil, body, &h)
	return &h, err
}

// --- Memory ---

func (a *App) Remember(m MemoryItem) (*MemoryItem, error) {
	if strings.TrimSpace(m.Text) == "" {
		return nil, errors.New("nothing to remember")
	}
	if m.Scope == "" {
		m.Scope = "project"
	}
	if m.Kind == "" {
		m.Kind = "note"
	}
	if m.ScopeName == "" {
		switch m.Scope {
		case "project":
			m.ScopeName = a.project
			if m.ScopeName == "" {
				return nil, errors.New("no project here (not in a git repository): name the project, or use scope person or shared")
			}
		case "person":
			m.ScopeName = a.cfg.Person
		}
	}
	m.Refs = a.refs(m.Refs)
	if m.AuthorAgent == "" {
		m.AuthorAgent = a.agent
	}
	m.AuthorPerson = a.cfg.Person
	var out MemoryItem
	if err := a.api.do("POST", "/v1/memory", nil, m, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

type RecallOpts struct {
	Query       string
	Kind        string
	Scope       string
	AllProjects bool
	Limit       int
}

func (a *App) Recall(o RecallOpts) ([]MemoryItem, error) {
	q := url.Values{}
	if o.Query != "" {
		q.Set("q", o.Query)
	}
	if o.Kind != "" {
		q.Set("kind", o.Kind)
	}
	if o.Scope != "" {
		q.Set("scope", o.Scope)
	}
	if !o.AllProjects && o.Scope == "" && a.project != "" {
		q.Set("project", a.project)
		q.Set("person", a.cfg.Person)
	}
	if o.Limit > 0 {
		q.Set("limit", fmt.Sprint(o.Limit))
	}
	var out []MemoryItem
	err := a.api.do("GET", "/v1/memory", q, nil, &out)
	return out, err
}

// --- Usage ---

func (a *App) Usage(since, by string) ([]UsageRow, error) {
	var out []UsageRow
	err := a.api.do("GET", "/v1/usage", url.Values{"since": {since}, "by": {by}}, nil, &out)
	return out, err
}

// --- Rendering ---

func (a *App) renderBriefing(h *Handoff, mem []MemoryItem, claimed bool) string {
	var b strings.Builder
	w := func(f string, args ...any) { fmt.Fprintf(&b, f, args...) }
	w("# Handoff %s\n\n", h.ID)
	w("From **%s**", h.From.Agent)
	if h.From.Person != "" {
		w(" (%s)", h.From.Person)
	}
	w(" to **%s**", h.To.Agent)
	if h.Project != "" {
		w(", project `%s`", h.Project)
	}
	if h.CreatedAt != nil {
		w(", created %s", h.CreatedAt.Local().Format("2 Jan 15:04"))
	}
	w(".\n\n## Goal\n%s\n\n## Done means\n%s\n", h.Goal, orNone(h.DoneMeans))
	if len(h.Context.Decisions) > 0 {
		w("\n## Decisions already made (don't reopen without reason)\n")
		for _, d := range h.Context.Decisions {
			w("- %s", d.What)
			if d.Why != "" {
				w(". Why: %s", d.Why)
			}
			w("\n")
		}
	}
	if len(h.Context.Constraints) > 0 {
		w("\n## Constraints\n")
		for _, c := range h.Context.Constraints {
			w("- %s\n", c)
		}
	}
	if len(h.Context.Tried) > 0 {
		w("\n## Already tried\n")
		for _, t := range h.Context.Tried {
			w("- %s", t.What)
			if t.Result != "" {
				w(": %s", t.Result)
			}
			w("\n")
		}
	}
	if h.Context.Notes != "" {
		w("\n## Notes\n%s\n", h.Context.Notes)
	}
	if len(h.Artifacts) > 0 {
		w("\n## Artifacts\n")
		for _, s := range h.Artifacts {
			if p := a.cfg.fromRef(s); p != s {
				w("- %s (`%s`)\n", p, s)
			} else {
				w("- %s\n", s)
			}
		}
	}
	if len(h.OpenQuestions) > 0 {
		w("\n## Open questions\n")
		for _, q := range h.OpenQuestions {
			w("- %s\n", q)
		}
	}
	if len(mem) > 0 {
		w("\n## Shared memory for this project\n")
		for _, m := range mem {
			w("- [%s] %s", m.Kind, m.Text)
			for _, r := range m.Refs {
				w(" (%s)", a.cfg.fromRef(r))
			}
			w(" `%s`\n", m.ID)
		}
	}
	w("\n---\n")
	if claimed {
		who := h.PickedUpBy
		if who == "" {
			who = a.agent
		}
		w("You (%s) have picked this up. ", orDash(who))
	} else {
		w("Peek only: not picked up. ")
	}
	w("Save new decisions with `ccmd remember --kind decision \"...\"`. ")
	w("To hand back, run `ccmd handoff --to %s ...`.\n", h.From.Agent)
	return b.String()
}

func orNone(s string) string {
	if strings.TrimSpace(s) == "" {
		return "_not stated: ask before assuming_"
	}
	return s
}

func renderHandoffList(hs []Handoff) string {
	if len(hs) == 0 {
		return "No handoffs.\n"
	}
	var b strings.Builder
	tw := tabwriter.NewWriter(&b, 0, 2, 2, ' ', 0)
	fmt.Fprintln(tw, "ID\tSTATUS\tFROM\tTO\tPROJECT\tAGE\tGOAL")
	for _, h := range hs {
		age := ""
		if h.CreatedAt != nil {
			age = shortAge(time.Since(*h.CreatedAt))
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%s\t%s\n", h.ID, h.Status, h.From.Agent, h.To.Agent, h.Project, age, truncate(h.Goal, 60))
	}
	tw.Flush()
	return b.String()
}

func (a *App) renderMemory(items []MemoryItem) string {
	if len(items) == 0 {
		return "Nothing found.\n"
	}
	var b strings.Builder
	for _, m := range items {
		scope := m.Scope
		if m.ScopeName != "" {
			scope += ":" + m.ScopeName
		}
		fmt.Fprintf(&b, "%s  [%s, %s, by %s]\n  %s\n", m.ID, m.Kind, scope, m.AuthorAgent, m.Text)
		for _, r := range m.Refs {
			fmt.Fprintf(&b, "  ref: %s\n", a.cfg.fromRef(r))
		}
		if m.ReplacedBy != "" {
			fmt.Fprintf(&b, "  (replaced by %s)\n", m.ReplacedBy)
		}
	}
	return b.String()
}

func renderUsage(rows []UsageRow, since, by string) string {
	if len(rows) == 0 {
		return fmt.Sprintf("No usage recorded in the last %s. Is telemetry on? Run `ccmd doctor`.\n", since)
	}
	var b strings.Builder
	fmt.Fprintf(&b, "Usage since %s, by %s\n\n", since, by)
	tw := tabwriter.NewWriter(&b, 0, 2, 2, ' ', tabwriter.AlignRight)
	fmt.Fprintln(tw, strings.ToUpper(by)+"\tSESSIONS\tREQUESTS\tINPUT\tOUTPUT\tCACHE READ\tCACHE WRITE\tREASONING\tCOST (API EQUIV.)\t")
	for _, r := range rows {
		cost := "-"
		if r.CostUSD != nil {
			cost = fmt.Sprintf("$%.2f", *r.CostUSD)
		}
		fmt.Fprintf(tw, "%s\t%d\t%d\t%s\t%s\t%s\t%s\t%s\t%s\t\n", r.Key, r.Sessions, r.Requests,
			human(r.InputTokens), human(r.OutputTokens), human(r.CacheReadTokens),
			human(r.CacheWriteTokens), human(r.ReasoningTokens), cost)
	}
	tw.Flush()
	b.WriteString("\nTokens are what each CLI reported. On a subscription, cost is what the\nsame use would cost on the API, not what you pay.\n")
	return b.String()
}

func human(n int64) string {
	switch {
	case n >= 1_000_000:
		return fmt.Sprintf("%.1fM", float64(n)/1e6)
	case n >= 10_000:
		return fmt.Sprintf("%.0fk", float64(n)/1e3)
	case n >= 1_000:
		return fmt.Sprintf("%.1fk", float64(n)/1e3)
	}
	return fmt.Sprint(n)
}

func shortAge(d time.Duration) string {
	switch {
	case d < time.Minute:
		return "now"
	case d < time.Hour:
		return fmt.Sprintf("%dm", int(d.Minutes()))
	case d < 48*time.Hour:
		return fmt.Sprintf("%dh", int(d.Hours()))
	}
	return fmt.Sprintf("%dd", int(d.Hours()/24))
}

func truncate(s string, n int) string {
	r := []rune(s)
	if len(r) <= n {
		return s
	}
	return string(r[:n-1]) + "…"
}
