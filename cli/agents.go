package main

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// Finding the agents on this machine, for `ccmd setup` and `ccmd doctor`.
// An agent counts as present if its command is on PATH, its app is
// installed, or its config folder exists (desktop apps and IDE extensions
// often come without a command).

type AgentInfo struct {
	Key       string // connect target: claude, claude-desktop, codex, antigravity
	Label     string
	Found     bool
	Where     string // what gave it away
	Connected bool
}

// appDirs are where macOS apps live; a variable so tests can point it elsewhere.
var appDirs = func() []string {
	home, _ := os.UserHomeDir()
	return []string{"/Applications", filepath.Join(home, "Applications")}
}

func hasApp(name string) string {
	for _, d := range appDirs() {
		p := filepath.Join(d, name+".app")
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	return ""
}

func findAgent(home, key string) AgentInfo {
	a := AgentInfo{Key: key}
	look := func(cmd string, apps []string, dirs ...string) {
		if cmd != "" {
			if p, err := exec.LookPath(cmd); err == nil {
				a.Found, a.Where = true, p
				return
			}
		}
		for _, app := range apps {
			if p := hasApp(app); p != "" {
				a.Found, a.Where = true, p
				return
			}
		}
		for _, d := range dirs {
			if _, err := os.Stat(d); err == nil {
				a.Found, a.Where = true, d
				return
			}
		}
	}
	has := func(path, s string) bool {
		d, _ := readOrEmpty(path)
		return strings.Contains(d, s)
	}
	switch key {
	case "claude":
		a.Label = "Claude Code"
		look("claude", nil, filepath.Join(home, ".claude"))
		a.Connected = has(filepath.Join(home, ".claude", "CLAUDE.md"), mdBegin)
	case "claude-desktop":
		a.Label = "Claude desktop"
		look("", []string{"Claude"}, filepath.Dir(claudeDesktopConfig(home)))
		a.Connected = jsonHasServer(claudeDesktopConfig(home))
	case "codex":
		a.Label = "Codex (CLI, app, IDE)"
		look("codex", []string{"Codex", "ChatGPT"}, filepath.Join(home, ".codex"))
		a.Connected = has(filepath.Join(home, ".codex", "config.toml"), "[mcp_servers.ccmd]")
	case "antigravity":
		a.Label = "Antigravity"
		look("agy", []string{"Antigravity"}, filepath.Join(home, ".gemini", "config"))
		a.Connected = jsonHasServer(antigravityMCPConfig(home))
	}
	return a
}

func findAgents(home string) []AgentInfo {
	out := make([]AgentInfo, 0, len(agentTargets))
	for _, k := range agentTargets {
		out = append(out, findAgent(home, k))
	}
	return out
}

func jsonHasServer(path string) bool {
	d, _ := readOrEmpty(path)
	var cfg struct {
		MCPServers map[string]any `json:"mcpServers"`
	}
	_ = json.Unmarshal([]byte(d), &cfg)
	_, on := cfg.MCPServers["ccmd"]
	return on
}
