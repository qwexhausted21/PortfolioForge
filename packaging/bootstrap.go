// Native Linux/Windows installer wrapper. The payload is a Python zipapp;
// no application executable is cross-compiled or represented as frozen.
package main

import (
	_ "embed"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
)

//go:embed payload.pyz
var payload []byte

func pythonCommand() ([]string, error) {
	candidates := [][]string{{"python3"}, {"python"}}
	if runtime.GOOS == "windows" {
		candidates = [][]string{{"py", "-3"}, {"python.exe"}}
	}
	for _, candidate := range candidates {
		path, err := exec.LookPath(candidate[0])
		if err != nil {
			continue
		}
		args := append(append([]string{}, candidate[1:]...), "-I", "-c",
			"import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)")
		if exec.Command(path, args...).Run() == nil {
			return append([]string{path}, candidate[1:]...), nil
		}
	}
	return nil, errors.New("Python 3.11+ is required. Install Python and add it to PATH (or install py launcher on Windows).")
}

func run() error {
	if len(os.Args) > 3 {
		return errors.New("Usage: installer [--help | --uninstall | --wheelhouse DIRECTORY]")
	}
	if len(os.Args) == 2 && (os.Args[1] == "--help" || os.Args[1] == "-h") {
		fmt.Println("PortfolioForge v0.6.1-beta installer")
		fmt.Println("Run without arguments to install for the current user.")
		fmt.Println("Use --uninstall to remove this installed version, keeping user data.")
		fmt.Println("Optional --wheelhouse DIRECTORY installs from an explicit offline wheel directory.")
		fmt.Println("Requires Python 3.11+, Git, a supported GUI runtime, and pip access.")
		return nil
	}
	if len(os.Args) > 1 && !((len(os.Args) == 2 && os.Args[1] == "--uninstall") ||
		(len(os.Args) == 3 && os.Args[1] == "--wheelhouse")) {
		return errors.New("Unknown option. Use --help.")
	}
	python, err := pythonCommand()
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "portfolioforge-installer-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	archive := filepath.Join(dir, "payload.pyz")
	if err = os.WriteFile(archive, payload, 0600); err != nil {
		return err
	}
	args := append(append([]string{}, python[1:]...), "-I", archive)
	args = append(args, os.Args[1:]...)
	cmd := exec.Command(python[0], args...)
	cmd.Stdout, cmd.Stderr, cmd.Stdin = os.Stdout, os.Stderr, os.Stdin
	return cmd.Run()
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "PortfolioForge:", err)
		if runtime.GOOS == "windows" {
			fmt.Fprintln(os.Stderr, "Run this installer from a terminal to see the details.")
		}
		os.Exit(1)
	}
}
