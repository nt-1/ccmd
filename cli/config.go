package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// Host ports follow the same variables as docker-compose.yml and .env.
func port(env, def string) string {
	if v := os.Getenv(env); v != "" {
		return v
	}
	return def
}

func defaultEndpoint() string { return "http://127.0.0.1:" + port("CCMD_API_PORT", "8787") }

// Config lives in ~/.ccmd/config.json (or $CCMD_HOME/config.json).
type Config struct {
	Endpoint string            `json:"endpoint"`
	Token    string            `json:"token,omitempty"`
	Person   string            `json:"person,omitempty"`
	Roots    map[string]string `json:"roots"`
	// SetupDone is set by `ccmd setup`; until then, a bare `ccmd` runs it.
	SetupDone bool `json:"setup_done,omitempty"`
	path      string
}

func ccmdHome() string {
	if h := os.Getenv("CCMD_HOME"); h != "" {
		return h
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".ccmd")
}

func loadConfig() (*Config, error) {
	c := &Config{Endpoint: defaultEndpoint(), Roots: map[string]string{}}
	c.path = filepath.Join(ccmdHome(), "config.json")
	data, err := os.ReadFile(c.path)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	if err == nil {
		if err := json.Unmarshal(data, c); err != nil {
			return nil, fmt.Errorf("%s: %w", c.path, err)
		}
		if c.Roots == nil {
			c.Roots = map[string]string{}
		}
	}
	if v := os.Getenv("CCMD_URL"); v != "" {
		c.Endpoint = v
	}
	if v := os.Getenv("CCMD_TOKEN"); v != "" {
		c.Token = v
	}
	if v := os.Getenv("CCMD_PERSON"); v != "" {
		c.Person = v
	}
	if c.Person == "" {
		c.Person = os.Getenv("USER")
	}
	return c, nil
}

func (c *Config) save() error {
	if err := os.MkdirAll(filepath.Dir(c.path), 0o700); err != nil {
		return err
	}
	data, _ := json.MarshalIndent(c, "", "  ")
	return os.WriteFile(c.path, append(data, '\n'), 0o600)
}

// detectAgent names the agent running this process. Agents launched by
// `ccmd connect` get CCMD_AGENT set explicitly; otherwise we look for the
// environment each CLI sets for its child processes.
func detectAgent() string {
	if v := os.Getenv("CCMD_AGENT"); v != "" {
		return v
	}
	if os.Getenv("CLAUDECODE") == "1" {
		return "claude-code"
	}
	if os.Getenv("GEMINI_CLI") == "1" {
		return "gemini"
	}
	for _, kv := range os.Environ() {
		if strings.HasPrefix(kv, "CODEX_") {
			return "codex"
		}
	}
	return ""
}

// detectProject is the git repository name, or the folder name. It is empty
// when there is no meaningful folder: desktop apps start MCP servers in / or
// the home folder, and then the agent must name the project itself.
func detectProject(dir string) string {
	if v := os.Getenv("CCMD_PROJECT"); v != "" {
		return v
	}
	cmd := exec.Command("git", "rev-parse", "--show-toplevel")
	cmd.Dir = dir
	if out, err := cmd.Output(); err == nil {
		return filepath.Base(strings.TrimSpace(string(out)))
	}
	home, _ := os.UserHomeDir()
	if clean := filepath.Clean(dir); dir == "" || clean == "/" || clean == filepath.Clean(home) || clean == filepath.Dir(clean) {
		return ""
	}
	return filepath.Base(dir)
}

// --- Named roots: portable references such as work:/ccmd/docs/design.md ---

var refPattern = regexp.MustCompile(`^([A-Za-z0-9_-]+):/(.*)$`)

func expandHome(p string) string {
	if p == "~" || strings.HasPrefix(p, "~/") {
		home, _ := os.UserHomeDir()
		return filepath.Join(home, strings.TrimPrefix(p, "~"))
	}
	return p
}

func looksLikePath(s, cwd string) bool {
	if strings.HasPrefix(s, "/") || strings.HasPrefix(s, "~") ||
		strings.HasPrefix(s, "./") || strings.HasPrefix(s, "../") {
		return true
	}
	if strings.ContainsAny(s, " \t") || strings.Contains(s, "://") {
		return false
	}
	_, err := os.Stat(filepath.Join(cwd, s))
	return err == nil
}

// toRef turns a local path into a portable reference when it sits under a
// named root. Anything that is not a path (a URL, a branch, a PR) is kept.
func (c *Config) toRef(s, cwd string) string {
	if m := refPattern.FindStringSubmatch(s); m != nil {
		if _, ok := c.Roots[m[1]]; ok {
			return s // already a reference
		}
	}
	if !looksLikePath(s, cwd) {
		return s
	}
	abs := expandHome(s)
	if !filepath.IsAbs(abs) {
		abs = filepath.Join(cwd, abs)
	}
	abs = filepath.Clean(abs)
	names := make([]string, 0, len(c.Roots))
	for n := range c.Roots {
		names = append(names, n)
	}
	// Most specific root wins.
	sort.Slice(names, func(i, j int) bool { return len(c.Roots[names[i]]) > len(c.Roots[names[j]]) })
	for _, n := range names {
		root := filepath.Clean(c.Roots[n])
		if abs == root {
			return n + ":/"
		}
		if rel, err := filepath.Rel(root, abs); err == nil && !strings.HasPrefix(rel, "..") {
			return n + ":/" + filepath.ToSlash(rel)
		}
	}
	return abs
}

// fromRef resolves a reference to an absolute path on this machine. Unknown
// roots are left as they are, so the reader can see what was meant.
func (c *Config) fromRef(s string) string {
	m := refPattern.FindStringSubmatch(s)
	if m == nil {
		return s
	}
	root, ok := c.Roots[m[1]]
	if !ok {
		return s
	}
	return filepath.Join(root, filepath.FromSlash(m[2]))
}
