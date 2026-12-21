package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"sync"
)

// A small MCP server over stdio (newline-delimited JSON-RPC 2.0). Each tool
// calls the same App methods as the CLI, so the two never drift apart.

type rpcRequest struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params,omitempty"`
}

type rpcError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

type rpcResponse struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  any             `json:"result,omitempty"`
	Error   *rpcError       `json:"error,omitempty"`
}

type mcpTool struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	InputSchema map[string]any `json:"inputSchema"`
}

func obj(props map[string]any, required ...string) map[string]any {
	s := map[string]any{"type": "object", "properties": props}
	if len(required) > 0 {
		s["required"] = required
	}
	return s
}

func str(desc string) map[string]any { return map[string]any{"type": "string", "description": desc} }
func strs(desc string) map[string]any {
	return map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": desc}
}

var mcpTools = []mcpTool{
	{
		Name: "handoff",
		Description: "Hand the current task to another agent with full context, so it never has to be " +
			"re-explained. Use when the user asks to hand off, or before stopping mid-task.",
		InputSchema: obj(map[string]any{
			"to":         str("Who continues the work, in the user's words: Claude, Claude Code, Claude desktop, claude.ai, Codex, ChatGPT, Antigravity, Gemini, or any. 'Claude' means any Claude"),
			"goal":       str("The goal in one sentence"),
			"done_means": str("Testable completion criteria"),
			"decisions": map[string]any{"type": "array", "description": "Decisions made and why",
				"items": obj(map[string]any{"what": str("decision"), "why": str("reason")}, "what")},
			"constraints": strs("Constraints the next agent must respect"),
			"tried": map[string]any{"type": "array", "description": "What was tried and what happened",
				"items": obj(map[string]any{"what": str("attempt"), "result": str("outcome")}, "what")},
			"artifacts":      strs("Absolute file paths, branches, PRs, URLs"),
			"open_questions": strs("Questions still open"),
			"notes":          str("Anything else the next agent needs"),
			"checkpoint":     map[string]any{"type": "string", "enum": []string{"auto", "approve"}, "description": "approve: a human must approve before pickup"},
			"project":        str("Project name. Default: the current git repository. Required in desktop apps, which have no repository: use the name the user uses"),
			"open":           map[string]any{"type": "boolean", "description": "Open the other agent for the user, ready to pick up. Default true"},
		}, "goal", "done_means"),
	},
	{
		Name: "pickup",
		Description: "Pick up a handoff left by another agent and get the full briefing: goal, decisions " +
			"and why, constraints, what was tried, artifacts and project memory. Without an id, takes the " +
			"newest open handoff for you in this project.",
		InputSchema: obj(map[string]any{
			"id":      str("Handoff id (hof_...), optional"),
			"peek":    map[string]any{"type": "boolean", "description": "Show without claiming"},
			"project": str("Project name. Default: the current git repository. Required in desktop apps, which have no repository: use the name the user uses"),
		}),
	},
	{
		Name: "handoff_link",
		Description: "Make a secret link to a handoff for a chat that cannot connect to CCMD (Gemini web). " +
			"The user pastes it into that chat; opening it picks the handoff up. Expires in 24 hours by " +
			"default. Without an id, takes the newest open handoff for that agent.",
		InputSchema: obj(map[string]any{
			"id":        str("Handoff id (hof_...), optional"),
			"agent":     str("Who will open it. Default gemini"),
			"ttl_hours": map[string]any{"type": "integer", "description": "Hours before it expires, 1 to 168"},
			"project":   str("Project name, optional"),
		}),
	},
	{
		Name:        "list_handoffs",
		Description: "List handoffs for this project (or every project).",
		InputSchema: obj(map[string]any{
			"status":       map[string]any{"type": "string", "enum": []string{"open", "picked_up", "cancelled"}},
			"all_projects": map[string]any{"type": "boolean"},
		}),
	},
	{
		Name: "remember",
		Description: "Save a durable fact, decision, preference or note to shared memory, readable by every " +
			"agent and person. To correct an old item, pass its id in replaces.",
		InputSchema: obj(map[string]any{
			"text":     str("What to remember, self-contained"),
			"kind":     map[string]any{"type": "string", "enum": []string{"fact", "decision", "preference", "note"}},
			"scope":    map[string]any{"type": "string", "enum": []string{"project", "person", "shared"}, "description": "Default: project"},
			"refs":     strs("Related files (absolute paths) or URLs"),
			"replaces": str("Id of the item this supersedes (mem_...)"),
			"project":  str("Project name. Default: the current git repository. Required in desktop apps, which have no repository: use the name the user uses"),
		}, "text"),
	},
	{
		Name:        "recall",
		Description: "Search shared memory for this project, the person and shared items. Check before asking the user something another agent may already know.",
		InputSchema: obj(map[string]any{
			"query":        str("Words to search for; empty lists the newest items"),
			"kind":         map[string]any{"type": "string", "enum": []string{"fact", "decision", "preference", "note"}},
			"all_projects": map[string]any{"type": "boolean"},
			"limit":        map[string]any{"type": "integer"},
		}),
	},
	{
		Name:        "usage",
		Description: "Tokens and requests used per agent, model, session or day.",
		InputSchema: obj(map[string]any{
			"since": str("7d, 24h, 30m or an ISO date. Default 7d"),
			"by":    map[string]any{"type": "string", "enum": []string{"agent", "model", "session", "day"}},
		}),
	},
}

func serveMCP(app *App, in io.Reader, out io.Writer) error {
	sc := bufio.NewScanner(in)
	sc.Buffer(make([]byte, 0, 1<<20), 16<<20)
	var mu sync.Mutex
	send := func(r rpcResponse) {
		mu.Lock()
		defer mu.Unlock()
		b, _ := json.Marshal(r)
		fmt.Fprintf(out, "%s\n", b)
	}
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" {
			continue
		}
		var req rpcRequest
		if err := json.Unmarshal([]byte(line), &req); err != nil {
			send(rpcResponse{JSONRPC: "2.0", ID: json.RawMessage("null"), Error: &rpcError{-32700, "parse error"}})
			continue
		}
		if len(req.ID) == 0 {
			continue // notification, such as notifications/initialized
		}
		result, rerr := handleMCP(app, req)
		resp := rpcResponse{JSONRPC: "2.0", ID: req.ID}
		if rerr != nil {
			resp.Error = rerr
		} else {
			resp.Result = result
		}
		send(resp)
	}
	return sc.Err()
}

func handleMCP(app *App, req rpcRequest) (any, *rpcError) {
	switch req.Method {
	case "initialize":
		var p struct {
			ProtocolVersion string `json:"protocolVersion"`
		}
		_ = json.Unmarshal(req.Params, &p)
		if p.ProtocolVersion == "" {
			p.ProtocolVersion = "2025-06-18"
		}
		return map[string]any{
			"protocolVersion": p.ProtocolVersion,
			"capabilities":    map[string]any{"tools": map[string]any{}},
			"serverInfo":      map[string]any{"name": "ccmd", "version": version},
			"instructions": "CCMD gives you shared memory and handoffs with the user's other agents. " +
				"Use pickup when the user says to pick up or continue a handoff; handoff when asked to hand " +
				"work to another agent; remember for durable decisions; recall before asking the user " +
				"something they may have told another agent.",
		}, nil
	case "ping":
		return map[string]any{}, nil
	case "tools/list":
		return map[string]any{"tools": mcpTools}, nil
	case "tools/call":
		var p struct {
			Name      string          `json:"name"`
			Arguments json.RawMessage `json:"arguments"`
		}
		if err := json.Unmarshal(req.Params, &p); err != nil {
			return nil, &rpcError{-32602, "bad params"}
		}
		if len(p.Arguments) == 0 {
			p.Arguments = json.RawMessage("{}")
		}
		text, err := callTool(app, p.Name, p.Arguments)
		if err != nil {
			return map[string]any{"content": []map[string]string{{"type": "text", "text": "Error: " + err.Error()}}, "isError": true}, nil
		}
		return map[string]any{"content": []map[string]string{{"type": "text", "text": text}}}, nil
	}
	return nil, &rpcError{-32601, "method not found: " + req.Method}
}

func callTool(app *App, name string, raw json.RawMessage) (string, error) {
	switch name {
	case "handoff":
		var a struct {
			To            string     `json:"to"`
			Goal          string     `json:"goal"`
			DoneMeans     string     `json:"done_means"`
			Decisions     []Decision `json:"decisions"`
			Constraints   []string   `json:"constraints"`
			Tried         []Tried    `json:"tried"`
			Artifacts     []string   `json:"artifacts"`
			OpenQuestions []string   `json:"open_questions"`
			Notes         string     `json:"notes"`
			Checkpoint    string     `json:"checkpoint"`
			Project       string     `json:"project"`
			Open          *bool      `json:"open"`
		}
		if err := json.Unmarshal(raw, &a); err != nil {
			return "", err
		}
		h, err := app.CreateHandoff(Handoff{
			To: Party{Agent: a.To}, Goal: a.Goal, DoneMeans: a.DoneMeans, Project: a.Project,
			Context:   Context{Decisions: a.Decisions, Constraints: a.Constraints, Tried: a.Tried, Notes: a.Notes},
			Artifacts: a.Artifacts, OpenQuestions: a.OpenQuestions, Checkpoint: a.Checkpoint,
		})
		if err != nil {
			return "", err
		}
		msg := fmt.Sprintf("Handoff %s created for %s in project %s. ", h.ID, h.To.Agent, h.Project)
		return msg + "Tell the user: " + app.OpenAgent(h, a.Open == nil || *a.Open), nil
	case "pickup":
		var a struct {
			ID      string `json:"id"`
			Peek    bool   `json:"peek"`
			Project string `json:"project"`
		}
		if err := json.Unmarshal(raw, &a); err != nil {
			return "", err
		}
		if a.Project != "" {
			app.project = a.Project
		}
		return app.Pickup(a.ID, a.Peek)
	case "handoff_link":
		var a struct {
			ID       string `json:"id"`
			Agent    string `json:"agent"`
			TTLHours int    `json:"ttl_hours"`
			Project  string `json:"project"`
		}
		if err := json.Unmarshal(raw, &a); err != nil {
			return "", err
		}
		if a.Project != "" {
			app.project = a.Project
		}
		l, err := app.CreateLink(a.ID, a.Agent, a.TTLHours)
		if err != nil {
			return "", err
		}
		return renderLink(l) + "\nTell the user to paste this into " + l.Agent + ":\n" + linkPrompt(l.URL), nil
	case "list_handoffs":
		var a struct {
			Status      string `json:"status"`
			AllProjects bool   `json:"all_projects"`
		}
		if err := json.Unmarshal(raw, &a); err != nil {
			return "", err
		}
		hs, err := app.ListHandoffs(a.Status, a.AllProjects, false)
		if err != nil {
			return "", err
		}
		return renderHandoffList(hs), nil
	case "remember":
		var a struct {
			Text     string   `json:"text"`
			Kind     string   `json:"kind"`
			Scope    string   `json:"scope"`
			Refs     []string `json:"refs"`
			Replaces string   `json:"replaces"`
			Project  string   `json:"project"`
		}
		if err := json.Unmarshal(raw, &a); err != nil {
			return "", err
		}
		if a.Project != "" {
			app.project = a.Project
		}
		m, err := app.Remember(MemoryItem{Text: a.Text, Kind: a.Kind, Scope: a.Scope, Refs: a.Refs, Replaces: a.Replaces})
		if err != nil {
			return "", err
		}
		return fmt.Sprintf("Remembered %s (%s, %s:%s).", m.ID, m.Kind, m.Scope, m.ScopeName), nil
	case "recall":
		var o struct {
			Query       string `json:"query"`
			Kind        string `json:"kind"`
			AllProjects bool   `json:"all_projects"`
			Limit       int    `json:"limit"`
		}
		if err := json.Unmarshal(raw, &o); err != nil {
			return "", err
		}
		items, err := app.Recall(RecallOpts{Query: o.Query, Kind: o.Kind, AllProjects: o.AllProjects, Limit: o.Limit})
		if err != nil {
			return "", err
		}
		return app.renderMemory(items), nil
	case "usage":
		var a struct {
			Since string `json:"since"`
			By    string `json:"by"`
		}
		if err := json.Unmarshal(raw, &a); err != nil {
			return "", err
		}
		if a.Since == "" {
			a.Since = "7d"
		}
		if a.By == "" {
			a.By = "agent"
		}
		rows, err := app.Usage(a.Since, a.By)
		if err != nil {
			return "", err
		}
		return renderUsage(rows, a.Since, a.By), nil
	}
	return "", fmt.Errorf("unknown tool %q", name)
}
