// Command ccmd is the CCMD command line: handoffs between agents, shared
// memory and usage. It is a thin client: all logic lives in the CCMD API.
package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

var version = "0.1.0"

const usageText = `ccmd: shared memory and handoffs between your AI agents.

Handoffs
  ccmd handoff --to codex --goal "..." [--done "..."] [--decision "what | why"]...
               [--constraint "..."]... [--tried "what | result"]... [--artifact path]...
               [--question "..."]... [--notes "..."] [--checkpoint approve] [--file contract.json|-]
  ccmd pickup [id] [--peek] [--agent codex]    claim the newest handoff for you and print it
  ccmd pickup [id] --gemini [--ttl 24]         secret link for Gemini web: copies a prompt, opens Gemini
  ccmd unlink <id>                             revoke a handoff's links
  ccmd handoffs [--all] [--status open]        list handoffs
  ccmd approve <id> | ccmd cancel <id>

Memory
  ccmd remember [--kind fact|decision|preference|note] [--scope project|person|shared]
                [--ref path]... [--replaces mem_id] "text"
  ccmd recall [--kind k] [--scope s] [--all] [query]

Usage
  ccmd usage [--since 7d] [--by agent|model|session|day]

Setup
  ccmd use <url|local>                          point at a CCMD API
  ccmd root add <path> --as <name> | root list | root rm <name>
  ccmd connect [claude|claude-desktop|codex|all] [--dry-run]   wire agents to CCMD
  ccmd disconnect [claude|claude-desktop|codex|all]
  ccmd doctor
  ccmd mcp                                      MCP server over stdio (agents launch this)
  ccmd version

Most commands take --json. Set CCMD_AGENT, CCMD_PROJECT, CCMD_URL to override detection.
`

func main() {
	if err := run(os.Args[1:], os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "ccmd:", err)
		os.Exit(1)
	}
}

type multi []string

func (m *multi) String() string     { return strings.Join(*m, ", ") }
func (m *multi) Set(v string) error { *m = append(*m, v); return nil }

func split2(s string) (string, string) {
	a, b, _ := strings.Cut(s, " | ")
	return strings.TrimSpace(a), strings.TrimSpace(b)
}

// parse lets flags and positional arguments come in any order.
func parse(fs *flag.FlagSet, args []string) ([]string, error) {
	var pos []string
	for {
		if err := fs.Parse(args); err != nil {
			return nil, err
		}
		args = fs.Args()
		if len(args) == 0 {
			return pos, nil
		}
		if args[0] == "--" {
			return append(pos, args[1:]...), nil
		}
		pos = append(pos, args[0])
		args = args[1:]
	}
}

func printJSON(w io.Writer, v any) error {
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	return enc.Encode(v)
}

func run(args []string, out io.Writer) error {
	if len(args) == 0 || args[0] == "-h" || args[0] == "--help" || args[0] == "help" {
		fmt.Fprint(out, usageText)
		return nil
	}
	cmd, args := args[0], args[1:]
	switch cmd {
	case "version", "--version":
		fmt.Fprintln(out, "ccmd", version)
		return nil
	case "use":
		return cmdUse(args, out)
	case "root":
		return cmdRoot(args, out)
	case "connect":
		return cmdConnect(args, out, true)
	case "disconnect":
		return cmdConnect(args, out, false)
	}
	app, err := newApp()
	if err != nil {
		return err
	}
	switch cmd {
	case "handoff":
		return cmdHandoff(app, args, out)
	case "pickup":
		return cmdPickup(app, args, out)
	case "handoffs":
		return cmdHandoffs(app, args, out)
	case "unlink":
		if len(args) != 1 {
			return errors.New("usage: ccmd unlink <handoff id>")
		}
		n, err := app.RevokeLinks(args[0])
		if err != nil {
			return err
		}
		fmt.Fprintf(out, "%s: %d link(s) revoked\n", args[0], n)
		return nil
	case "approve", "cancel":
		if len(args) != 1 {
			return fmt.Errorf("usage: ccmd %s <handoff id>", cmd)
		}
		h, err := app.SimpleHandoffAction(args[0], cmd)
		if err != nil {
			return err
		}
		fmt.Fprintf(out, "%s: %s\n", h.ID, map[string]string{"approve": "approved", "cancel": "cancelled"}[cmd])
		return nil
	case "remember":
		return cmdRemember(app, args, out)
	case "recall":
		return cmdRecall(app, args, out)
	case "usage":
		return cmdUsage(app, args, out)
	case "doctor":
		return cmdDoctor(app, out)
	case "mcp":
		return serveMCP(app, os.Stdin, out)
	}
	return fmt.Errorf("unknown command %q (try `ccmd help`)", cmd)
}

func cmdHandoff(app *App, args []string, out io.Writer) error {
	fs := flag.NewFlagSet("handoff", flag.ContinueOnError)
	var h Handoff
	var decisions, constraints, tried, artifacts, questions multi
	file := fs.String("file", "", "contract as JSON (path, or - for stdin)")
	fs.StringVar(&h.To.Agent, "to", "", "agent to hand to: claude-code, codex, gemini or any")
	fs.StringVar(&h.Goal, "goal", "", "one sentence")
	fs.StringVar(&h.DoneMeans, "done", "", "testable completion criteria")
	fs.StringVar(&h.Context.Notes, "notes", "", "anything else the next agent needs")
	fs.StringVar(&h.Checkpoint, "checkpoint", "", "auto or approve (a human approves before pickup)")
	fs.StringVar(&h.Project, "project", "", "project (default: git repo name)")
	fs.StringVar(&app.agent, "agent", app.agent, "who is handing off")
	fs.Var(&decisions, "decision", `"what | why", repeatable`)
	fs.Var(&constraints, "constraint", "repeatable")
	fs.Var(&tried, "tried", `"what | result", repeatable`)
	fs.Var(&artifacts, "artifact", "path, branch, PR or URL; repeatable")
	fs.Var(&questions, "question", "open question; repeatable")
	asJSON := fs.Bool("json", false, "print the created handoff as JSON")
	if _, err := parse(fs, args); err != nil {
		return err
	}
	if *file != "" {
		var data []byte
		var err error
		if *file == "-" {
			data, err = io.ReadAll(os.Stdin)
		} else {
			data, err = os.ReadFile(*file)
		}
		if err != nil {
			return err
		}
		var fromFile Handoff
		if err := json.Unmarshal(data, &fromFile); err != nil {
			return fmt.Errorf("contract is not valid JSON: %w", err)
		}
		// Flags win over the file where both are given.
		if h.To.Agent == "" {
			h.To = fromFile.To
		}
		if h.Goal == "" {
			h.Goal = fromFile.Goal
		}
		if h.DoneMeans == "" {
			h.DoneMeans = fromFile.DoneMeans
		}
		if h.Context.Notes == "" {
			h.Context.Notes = fromFile.Context.Notes
		}
		if h.Checkpoint == "" {
			h.Checkpoint = fromFile.Checkpoint
		}
		if h.Project == "" {
			h.Project = fromFile.Project
		}
		h.From = fromFile.From
		h.Context.Decisions = fromFile.Context.Decisions
		h.Context.Constraints = fromFile.Context.Constraints
		h.Context.Tried = fromFile.Context.Tried
		h.Artifacts = fromFile.Artifacts
		h.OpenQuestions = fromFile.OpenQuestions
	}
	for _, d := range decisions {
		what, why := split2(d)
		h.Context.Decisions = append(h.Context.Decisions, Decision{What: what, Why: why})
	}
	for _, t := range tried {
		what, res := split2(t)
		h.Context.Tried = append(h.Context.Tried, Tried{What: what, Result: res})
	}
	h.Context.Constraints = append(h.Context.Constraints, constraints...)
	h.Artifacts = append(h.Artifacts, artifacts...)
	h.OpenQuestions = append(h.OpenQuestions, questions...)
	created, err := app.CreateHandoff(h)
	if err != nil {
		return err
	}
	if *asJSON {
		return printJSON(out, created)
	}
	fmt.Fprintf(out, "Handoff %s created for %s (project %s).\n", created.ID, created.To.Agent, created.Project)
	if created.Checkpoint == "approve" {
		fmt.Fprintf(out, "It waits for a human: ccmd approve %s\n", created.ID)
	}
	fmt.Fprintf(out, "In the other agent, run: ccmd pickup %s\n", created.ID)
	return nil
}

func cmdPickup(app *App, args []string, out io.Writer) error {
	fs := flag.NewFlagSet("pickup", flag.ContinueOnError)
	peek := fs.Bool("peek", false, "show without claiming")
	gemini := fs.Bool("gemini", false, "make a link for Gemini web, copy a prompt and open Gemini")
	link := fs.Bool("link", false, "make a secret link for a chat with no connector (with --agent)")
	ttl := fs.Int("ttl", 0, "link lifetime in hours (default 24, at most 168)")
	fs.StringVar(&app.agent, "agent", app.agent, "who is picking up")
	fs.StringVar(&app.project, "project", app.project, "project")
	pos, err := parse(fs, args)
	if err != nil {
		return err
	}
	id := ""
	if len(pos) > 0 {
		id = pos[0]
	}
	if *gemini || *link {
		agent := app.agent
		if *gemini || !flagSet(fs, "agent") {
			agent = "gemini" // the detected agent is whoever runs ccmd, not the chat
		}
		l, err := app.CreateLink(id, agent, *ttl)
		if err != nil {
			return err
		}
		fmt.Fprint(out, renderLink(l))
		if !*gemini {
			return nil
		}
		prompt := linkPrompt(l.URL)
		if err := copyText(prompt); err != nil {
			fmt.Fprintf(out, "\nPaste this into Gemini:\n%s\n", prompt)
		} else {
			fmt.Fprintln(out, "\nCopied a prompt with the link. Paste it into Gemini.")
		}
		_ = openURL("https://gemini.google.com/app")
		return nil
	}
	text, err := app.Pickup(id, *peek)
	if err != nil {
		return err
	}
	fmt.Fprint(out, text)
	return nil
}

func cmdHandoffs(app *App, args []string, out io.Writer) error {
	fs := flag.NewFlagSet("handoffs", flag.ContinueOnError)
	all := fs.Bool("all", false, "every project")
	status := fs.String("status", "", "open, picked_up or cancelled")
	asJSON := fs.Bool("json", false, "JSON output")
	if _, err := parse(fs, args); err != nil {
		return err
	}
	hs, err := app.ListHandoffs(*status, *all, false)
	if err != nil {
		return err
	}
	if *asJSON {
		return printJSON(out, hs)
	}
	fmt.Fprint(out, renderHandoffList(hs))
	return nil
}

func cmdRemember(app *App, args []string, out io.Writer) error {
	fs := flag.NewFlagSet("remember", flag.ContinueOnError)
	var m MemoryItem
	var refs multi
	fs.StringVar(&m.Kind, "kind", "note", "fact, decision, preference or note")
	fs.StringVar(&m.Scope, "scope", "project", "project, person or shared")
	fs.StringVar(&m.ScopeName, "name", "", "project or person name (default: current)")
	fs.StringVar(&m.Replaces, "replaces", "", "id of the item this one supersedes")
	fs.StringVar(&app.project, "project", app.project, "project")
	fs.Var(&refs, "ref", "file or other reference; repeatable")
	asJSON := fs.Bool("json", false, "JSON output")
	pos, err := parse(fs, args)
	if err != nil {
		return err
	}
	m.Text = strings.Join(pos, " ")
	if m.Text == "-" {
		data, err := io.ReadAll(os.Stdin)
		if err != nil {
			return err
		}
		m.Text = strings.TrimSpace(string(data))
	}
	m.Refs = refs
	item, err := app.Remember(m)
	if err != nil {
		return err
	}
	if *asJSON {
		return printJSON(out, item)
	}
	fmt.Fprintf(out, "Remembered %s (%s, %s:%s).\n", item.ID, item.Kind, item.Scope, item.ScopeName)
	return nil
}

func cmdRecall(app *App, args []string, out io.Writer) error {
	fs := flag.NewFlagSet("recall", flag.ContinueOnError)
	var o RecallOpts
	fs.StringVar(&o.Kind, "kind", "", "filter by kind")
	fs.StringVar(&o.Scope, "scope", "", "filter by scope")
	fs.BoolVar(&o.AllProjects, "all", false, "every project")
	fs.IntVar(&o.Limit, "limit", 20, "max items")
	fs.StringVar(&app.project, "project", app.project, "project")
	asJSON := fs.Bool("json", false, "JSON output")
	pos, err := parse(fs, args)
	if err != nil {
		return err
	}
	o.Query = strings.Join(pos, " ")
	items, err := app.Recall(o)
	if err != nil {
		return err
	}
	if *asJSON {
		return printJSON(out, items)
	}
	fmt.Fprint(out, app.renderMemory(items))
	return nil
}

func cmdUsage(app *App, args []string, out io.Writer) error {
	fs := flag.NewFlagSet("usage", flag.ContinueOnError)
	since := fs.String("since", "7d", "7d, 24h, 30m or an ISO date")
	by := fs.String("by", "agent", "agent, model, session or day")
	asJSON := fs.Bool("json", false, "JSON output")
	if _, err := parse(fs, args); err != nil {
		return err
	}
	rows, err := app.Usage(*since, *by)
	if err != nil {
		return err
	}
	if *asJSON {
		return printJSON(out, rows)
	}
	fmt.Fprint(out, renderUsage(rows, *since, *by))
	return nil
}

func cmdUse(args []string, out io.Writer) error {
	if len(args) != 1 {
		return errors.New("usage: ccmd use <url|local>")
	}
	cfg, err := loadConfig()
	if err != nil {
		return err
	}
	cfg.Endpoint = args[0]
	if args[0] == "local" {
		cfg.Endpoint = defaultEndpoint()
	}
	if err := cfg.save(); err != nil {
		return err
	}
	fmt.Fprintf(out, "Using %s\n", cfg.Endpoint)
	return nil
}

func cmdRoot(args []string, out io.Writer) error {
	cfg, err := loadConfig()
	if err != nil {
		return err
	}
	if len(args) == 0 || args[0] == "list" {
		if len(cfg.Roots) == 0 {
			fmt.Fprintln(out, "No roots. Add one: ccmd root add ~/Documents/Work --as work")
			return nil
		}
		names := make([]string, 0, len(cfg.Roots))
		for n := range cfg.Roots {
			names = append(names, n)
		}
		sort.Strings(names)
		for _, n := range names {
			fmt.Fprintf(out, "%s:/  ->  %s\n", n, cfg.Roots[n])
		}
		return nil
	}
	switch args[0] {
	case "add":
		fs := flag.NewFlagSet("root add", flag.ContinueOnError)
		name := fs.String("as", "", "short name, such as work")
		pos, err := parse(fs, args[1:])
		if err != nil {
			return err
		}
		if len(pos) != 1 || *name == "" {
			return errors.New("usage: ccmd root add <path> --as <name>")
		}
		if !refPattern.MatchString(*name + ":/") {
			return errors.New("root names use letters, digits, - and _ only")
		}
		abs, err := filepath.Abs(expandHome(pos[0]))
		if err != nil {
			return err
		}
		if st, err := os.Stat(abs); err != nil || !st.IsDir() {
			return fmt.Errorf("%s is not a folder", abs)
		}
		cfg.Roots[*name] = abs
		if err := cfg.save(); err != nil {
			return err
		}
		fmt.Fprintf(out, "%s:/ now means %s on this machine.\n", *name, abs)
		return nil
	case "rm", "remove":
		if len(args) != 2 {
			return errors.New("usage: ccmd root rm <name>")
		}
		delete(cfg.Roots, args[1])
		return cfg.save()
	}
	return fmt.Errorf("unknown root command %q", args[0])
}
