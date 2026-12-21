package main

import (
	"fmt"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

// After a handoff, CCMD opens the agent that continues the work, so "continue
// this in Codex" is the whole job for the person:
//   - CLI agents start in a new Terminal tab, in the project folder, with the
//     pickup request already typed in;
//   - desktop apps open with the request on the clipboard;
//   - claude.ai and ChatGPT open with the request typed in;
//   - Gemini web: the handoff is already in the Gemini Notebook (the API
//     adds it); Gemini opens with the request on the clipboard.
// The start hook (`ccmd inbox --hook`) is the safety net when the agent was
// already open or is opened later by hand.

func pickupPrompt(id string) string {
	return "Pick up CCMD handoff " + id + " and continue the work."
}

// Chats that open with a prompt already typed in (mirrors agents.py PREFILL).
var prefill = map[string]string{
	"claude-ai": "https://claude.ai/new?q=",
	"chatgpt":   "https://chatgpt.com/?q=",
}

// newTerminalTab runs a shell command in a new Terminal tab. A variable for tests.
var newTerminalTab = func(command string) error {
	if runtime.GOOS != "darwin" {
		return fmt.Errorf("opening a terminal is only supported on macOS")
	}
	esc := strings.NewReplacer(`\`, `\\`, `"`, `\"`).Replace(command)
	return exec.Command("osascript",
		"-e", `tell application "Terminal"`,
		"-e", "activate",
		"-e", `do script "`+esc+`"`,
		"-e", "end tell").Run()
}

// openApp starts a macOS app by name. A variable for tests.
var openApp = func(name string) error {
	if runtime.GOOS != "darwin" {
		return fmt.Errorf("opening apps is only supported on macOS")
	}
	return exec.Command("open", "-a", name).Run()
}

// lookPath finds a command. A variable for tests.
var lookPath = exec.LookPath

// projectDir is where a CLI agent should start for a project: here if this is
// the project, else a folder of that name under a named root, else home.
func (a *App) projectDir(project string) string {
	if project != "" && detectProject(a.cwd) == project {
		return a.cwd
	}
	for _, root := range a.cfg.Roots {
		if filepath.Base(root) == project {
			return root
		}
		p := filepath.Join(root, project)
		if st, err := os.Stat(p); err == nil && st.IsDir() {
			return p
		}
	}
	if detectProject(a.cwd) != "" && project == "" {
		return a.cwd
	}
	home, _ := os.UserHomeDir()
	return home
}

// OpenAgent opens the agent a handoff is for (unless open is false or
// CCMD_NO_OPEN=1) and says what happened, in a sentence for the person. It
// never fails: the fallback is to tell them what to say in the other agent.
func (a *App) OpenAgent(h *Handoff, open bool) string {
	if h.To.Agent == "gemini" {
		return geminiNote(h, open && os.Getenv("CCMD_NO_OPEN") != "1")
	}
	manual := `In the other agent, say "continue" (or run ` + "`ccmd pickup " + h.ID + "`" + `).`
	if h.Checkpoint == "approve" {
		return "It waits for approval first: `ccmd approve " + h.ID + "`. Then, " + lowerFirst(manual)
	}
	if !open || os.Getenv("CCMD_NO_OPEN") == "1" {
		return manual
	}
	prompt := pickupPrompt(h.ID)
	to := h.To.Agent
	if to == "claude" { // any Claude: the one on this machine that can start by itself
		to = "claude-desktop"
		if _, err := lookPath("claude"); err == nil {
			to = "claude-code"
		}
	}
	cli := map[string][]string{
		"claude-code": {"claude"},
		"codex":       {"codex"},
		"antigravity": {"agy", "-i"},
	}
	apps := map[string][]string{
		"claude-code":    {"Claude"},
		"claude-desktop": {"Claude"},
		"codex":          {"Codex", "ChatGPT"},
		"antigravity":    {"Antigravity"},
	}
	names := map[string]string{
		"claude-code": "Claude Code", "claude-desktop": "Claude desktop", "codex": "Codex",
		"antigravity": "Antigravity", "claude-ai": "claude.ai", "chatgpt": "ChatGPT",
	}
	if argv, ok := cli[to]; ok {
		if _, err := lookPath(argv[0]); err == nil {
			dir := a.projectDir(h.Project)
			parts := []string{"cd", shellQuote(dir), "&&"}
			for _, p := range argv {
				parts = append(parts, shellQuote(p))
			}
			parts = append(parts, shellQuote(prompt))
			if err := newTerminalTab(strings.Join(parts, " ")); err == nil {
				return fmt.Sprintf("Opened %s in a new Terminal tab (%s); it is picking the handoff up.", names[to], dir)
			}
		}
	}
	if list, ok := apps[to]; ok {
		for _, app := range list {
			if hasApp(app) == "" {
				continue
			}
			copied := copyText(prompt) == nil
			if err := openApp(app); err != nil {
				break
			}
			if copied {
				return fmt.Sprintf("Opened %s. The request is on the clipboard: paste it into a new chat (or just say \"continue\").", app)
			}
			return fmt.Sprintf("Opened %s. In a new chat, say \"continue\".", app)
		}
	}
	if base, ok := prefill[to]; ok {
		if err := openURL(base + strings.ReplaceAll(url.QueryEscape(prompt), "+", "%20")); err == nil {
			return fmt.Sprintf("Opened %s with the request typed in; press Enter there.", names[to])
		}
	}
	return manual
}

func lowerFirst(s string) string {
	if s == "" {
		return s
	}
	return strings.ToLower(s[:1]) + s[1:]
}

// geminiNote says where a handoff for Gemini web is and how to pick it up.
func geminiNote(h *Handoff, open bool) string {
	if h.DeliveredTo == "" {
		if h.Checkpoint == "approve" && h.DeliveryError == "" {
			return "It goes to your Gemini Notebook once approved: ccmd approve " + h.ID
		}
		return "Not added to your Gemini Notebook: " + h.DeliveryError +
			"\nOnce fixed: ccmd notebook push " + h.ID
	}
	p := geminiPrompt(h)
	if open {
		_ = openURL("https://gemini.google.com/app")
		if copyText(p) == nil {
			return fmt.Sprintf("Added to your Gemini Notebook %q and opened Gemini. The request is on the clipboard: paste it (check Gemini Notebook is selected).", h.DeliveredTo)
		}
	}
	return fmt.Sprintf("Added to your Gemini Notebook %q. In Gemini web, say: %s", h.DeliveredTo, p)
}
