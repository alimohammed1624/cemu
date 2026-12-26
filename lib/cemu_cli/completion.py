"""Shell completion, generated from the argument parser."""
import argparse

NAMED = ("open", "status", "start", "stop", "restart", "enter", "run", "launch", "logs",
         "gpu", "remove", "compose", "autostart")


def commands(parser):
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    helps = {c.dest: c.help or "" for c in action._choices_actions}
    return {name: (helps[name], sorted(o for a in sub._actions for o in a.option_strings
                                       if o.startswith("--")))
            for name, sub in action.choices.items() if name in helps}


def script(shell, parser):
    return {"bash": _bash, "zsh": _zsh, "fish": _fish}[shell](commands(parser))


def _cases(found):
    return "\n".join(f"    {name}) options='{' '.join(options)}' ;;"
                     for name, (_, options) in found.items())


def _bash(found):
    return f"""# cemu completion for bash:  source <(cemu completion bash)
_cemu() {{
  local word=${{COMP_WORDS[COMP_CWORD]}} command=${{COMP_WORDS[1]}} options=
  COMPREPLY=()
  if [ "$COMP_CWORD" -eq 1 ]; then
    mapfile -t COMPREPLY < <(compgen -W '{' '.join(found)}' -- "$word")
    return
  fi
  case $command in
{_cases(found)}
  esac
  if [ "${{COMP_WORDS[COMP_CWORD-1]}}" = --share ]; then
    mapfile -t COMPREPLY < <(compgen -d -- "$word")
  elif [[ $word == -* ]]; then
    mapfile -t COMPREPLY < <(compgen -W "$options" -- "$word")
  elif [[ ' {' '.join(NAMED)} ' == *" $command "* ]]; then
    mapfile -t COMPREPLY < <(compgen -W "$(cemu list --names 2>/dev/null)" -- "$word")
  fi
}}
complete -F _cemu cemu
"""


def _zsh(found):
    names = "\n".join(f"    '{name}:{text.replace(chr(39), '')}'"
                      for name, (text, _) in found.items())
    return f"""#compdef cemu
# cemu completion for zsh:  source <(cemu completion zsh)
_cemu() {{
  local -a commands
  local options=
  commands=(
{names}
  )
  if (( CURRENT == 2 )); then
    _describe command commands
    return
  fi
  case $words[2] in
{_cases(found)}
  esac
  if [[ $words[CURRENT-1] == --share ]]; then
    _files -/
  elif [[ $words[CURRENT] == -* ]]; then
    compadd -- ${{=options}}
  elif [[ ' {' '.join(NAMED)} ' == *" $words[2] "* ]]; then
    compadd -- ${{(f)"$(cemu list --names 2>/dev/null)"}}
  fi
}}
if [ "$funcstack[1]" = _cemu ]; then _cemu "$@"; else compdef _cemu cemu; fi
"""


def _fish(found):
    lines = ["# cemu completion for fish:  cemu completion fish | source",
             "complete -c cemu -f"]
    for name, (text, options) in found.items():
        help_text = text.replace("'", "")
        lines.append(f"complete -c cemu -n __fish_use_subcommand -a {name} -d '{help_text}'")
        lines += [f"complete -c cemu -n '__fish_seen_subcommand_from {name}' -l {o[2:]}"
                  + (" -r -a '(__fish_complete_directories)'" if o == "--share" else "")
                  for o in options]
    lines.append(f"complete -c cemu -n '__fish_seen_subcommand_from {' '.join(NAMED)}' "
                 "-a '(cemu list --names 2>/dev/null)'")
    return "\n".join(lines) + "\n"
