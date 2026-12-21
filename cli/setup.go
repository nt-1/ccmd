package main

import (
	"bufio"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
)

// `ccmd setup` is the first-run experience: find the agents on this machine,
// connect them all after one yes, and list what is left for the person.
// It runs by itself the first time someone types `ccmd` with no command.

// stdin is where setup reads answers. A variable for tests.
var stdin io.Reader = os.Stdin

func cmdSetup(args []string, out io.Writer) error {
	fs := flag.NewFlagSet("setup", flag.ContinueOnError)
	yes := fs.Bool("yes", false, "connect everything found without asking")
	dry := fs.Bool("dry-run", false, "show what would change")
	if _, err := parse(fs, args); err != nil {
		return err
	}
	cfg, err := loadConfig()
	if err != nil {
		return err
	}
	interactive := !*yes && isTerminalReader(stdin)
	in := bufio.NewReader(stdin)
	ask := func(q string, def bool) bool {
		if *yes {
			return def
		}
		if !interactive {
			return false
		}
		hint := "[Y/n]"
		if !def {
			hint = "[y/N]"
		}
		fmt.Fprintf(out, "%s %s ", q, hint)
		line, _ := in.ReadString('\n')
		switch strings.ToLower(strings.TrimSpace(line)) {
		case "":
			return def
		case "y", "yes":
			return true
		}
		return false
	}

	fmt.Fprintln(out, "Setting up CCMD.")
	fmt.Fprintln(out)
	var health map[string]any
	apiUp := newClient(cfg).do("GET", "/healthz", nil, nil, &health) == nil
	if apiUp {
		fmt.Fprintf(out, "CCMD is running at %s.\n\n", cfg.Endpoint)
	} else {
		fmt.Fprintf(out, "CCMD is not running at %s yet. Start it with `make up` in the ccmd folder\n"+
			"(the agents can be connected now; they will reach it once it runs).\n\n", cfg.Endpoint)
	}

	home, _ := os.UserHomeDir()
	agents := findAgents(home)
	var todo []string // agents to connect
	fmt.Fprintln(out, "Agents on this machine:")
	for _, a := range agents {
		switch {
		case !a.Found:
			fmt.Fprintf(out, "  [ ] %-24s not found\n", a.Label)
		case a.Connected:
			fmt.Fprintf(out, "  [x] %-24s already connected\n", a.Label)
			todo = append(todo, a.Key) // reconnecting refreshes paths, ports and hooks
		default:
			fmt.Fprintf(out, "  [+] %-24s found (%s), will connect\n", a.Label, a.Where)
			todo = append(todo, a.Key)
		}
	}
	fmt.Fprintln(out)
	if len(todo) == 0 {
		fmt.Fprintln(out, "No agents found. Install Claude Code, Codex or Antigravity, then run `ccmd setup` again.")
	} else if !*yes && !interactive {
		fmt.Fprintln(out, "Run `ccmd setup --yes` to connect them.")
		return nil
	} else if ask("Connect them?", true) {
		if interactive {
			fmt.Fprintln(out)
		}
		if err := connectAgents(todo, true, *dry, out); err != nil {
			return err
		}
	} else {
		todo = nil
	}

	webChats := ask("\nDo you also use ChatGPT, claude.ai or Gemini in a browser?", false)

	var next []string
	for _, k := range todo {
		switch k {
		case "claude-desktop":
			next = append(next, "Claude desktop: quit and reopen it, then turn on \"ccmd\" once in a chat's connectors menu.")
		case "codex":
			next = append(next, "Codex: the first time it starts, type /hooks and trust ccmd's hook (it tells Codex about waiting handoffs).")
		case "claude", "antigravity":
			next = append(next, fmt.Sprintf("%s: restart any open session.", findAgent(home, k).Label))
		}
	}
	if webChats {
		next = append(next,
			"ChatGPT and claude.ai: they reach CCMD over the internet. Follow docs/remote.md once (a Tailscale tunnel and Google sign-in), then paste the /mcp address into each app's connector settings.",
			"Gemini web: nothing to add. Say \"continue this in Gemini\" in any agent and CCMD opens Gemini with a private link (needs the same tunnel).")
	}
	if len(next) > 0 {
		fmt.Fprintln(out, "\nLeft for you:")
		for _, n := range next {
			fmt.Fprintf(out, "  - %s\n", n)
		}
	}
	fmt.Fprintln(out, "\nFrom now on, say \"continue this in Codex\" (or Claude, Antigravity, ChatGPT, Gemini) in any agent.\nCCMD opens the other one, ready to go. `ccmd doctor` checks everything.")

	if !*dry {
		cfg.SetupDone = true
		if err := cfg.save(); err != nil {
			return err
		}
	}
	return nil
}

func isTerminalReader(r io.Reader) bool {
	f, ok := r.(*os.File)
	return ok && isTerminal(f)
}
