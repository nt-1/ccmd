package main

import (
	"os/exec"
	"runtime"
	"strings"
)

// copyText puts text on the clipboard (macOS pbcopy, else xclip or wl-copy).
// A variable so tests can replace it.
var copyText = func(text string) error {
	name, args := "pbcopy", []string{}
	if runtime.GOOS != "darwin" {
		if _, err := exec.LookPath("wl-copy"); err == nil {
			name = "wl-copy"
		} else {
			name, args = "xclip", []string{"-selection", "clipboard"}
		}
	}
	cmd := exec.Command(name, args...)
	cmd.Stdin = strings.NewReader(text)
	return cmd.Run()
}

// openURL opens a page in the default browser. A variable for tests.
var openURL = func(u string) error {
	name := "xdg-open"
	if runtime.GOOS == "darwin" {
		name = "open"
	}
	return exec.Command(name, u).Start()
}
