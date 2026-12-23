#!/usr/bin/env ruby
# frozen_string_literal: true

# Fixtures are data. Never execute a command from this list.
require_relative 'guard'

passed = 0
failures = []
check = lambda do |name, payload, expected|
  message = SaneGuard.check(payload.is_a?(String) ? payload : JSON.generate(payload))
  if (!message.nil?) == expected && !message.to_s.include?('PRIVATE_EXAMPLE')
    passed += 1
  else
    failures << name
  end
end

allow = [
  'git commit -m "--no-verify"', 'git commit --message "-n"', 'git push --dry-run --force-with-lease',
  'git push -nf origin topic', 'git clean -n -f', 'git push --force-if-includes origin main',
  'pwd', 'git status --short', 'git diff --check', 'git commit -m "Document git reset --hard"',
  'git -C "my project" push --dry-run', 'git clean -ndf', 'git clean --force --dry-run',
  'git push -n -f origin topic', 'git branch --list', 'git config --get core.hooksPath',
  'git show -- "file name"', 'git commit -m "Keep checks enabled"', 'git log --oneline',
  'rm -- -rf', 'echo "rm -rf directory"', 'grep "git push --force" docs.md',
  "cat <<'END'\ngit reset --hard\nEND", 'git add -- --no-verify',
  'printf "%s" "git clean -f"', 'echo "Café — 東京"', 'git diff -- .env.example'
]
block = [
  'git push --force-with-lease origin main', 'git push --force-with-lease=main origin main',
  'git push -vf origin main', 'git commit -an', 'git commit -m message --no-verify',
  'git reset --hard', 'git -C "my project" reset --hard HEAD', 'git clean -fd', 'git clean --force',
  'git push --force origin main', 'git push -f origin topic', 'git push origin +topic:main',
  'git push --mirror', 'git commit --no-verify', 'git push --no-verify', 'git commit -n',
  'git -c core.hooksPath=/example commit -m test', 'env MODE=test git reset --hard',
  'echo hello && git reset --hard', 'timeout 2 bash -c "git reset --hard"',
  "sh <<'END'\ngit reset --hard\nEND", 'echo "$(git clean -f)"',
  'rm -r tree', 'sudo /bin/rm -Rf tree', 'rm --recursive -- tree', 'ssh example "git reset --hard"',
  'git reset --hard PRIVATE_EXAMPLE', 'echo "unfinished'
]
{ false => allow, true => block }.each do |denied, samples|
  samples.each_with_index do |command, index|
    check.call("shell #{denied ? 'deny' : 'allow'} #{index}",
               { tool_name: 'Bash', tool_input: { command: command } }, denied)
  end
end

%w[.env .env.local config/.env.production .ssh/id_rsa .git/config .gnupg/private.key cert.p12].each do |path|
  check.call("protect #{path}", { tool_name: 'Write', tool_input: { file_path: path } }, true)
end
%w[.env.example .env.sample .env.template env.py .environment .github/README.md notes.md].each do |path|
  check.call("ordinary edit #{path}", { tool_name: 'Edit', tool_input: { file_path: path } }, false)
end
check.call('empty payload', '', true)
check.call('array payload', '[]', true)
check.call('malformed JSON', '{"PRIVATE_EXAMPLE"', true)
check.call('no tool', {}, true)
check.call('missing command', { tool_name: 'Bash', tool_input: {} }, true)
check.call('invalid command type', { tool_name: 'Bash', tool_input: { command: ['pwd'] } }, true)
check.call('notebook protected', { tool_name: 'NotebookEdit', tool_input: { notebook_path: '.env' } }, true)
check.call('invalid path type', { tool_name: 'Edit', tool_input: { file_path: ['.env'] } }, true)
check.call('missing path', { tool_name: 'Write', tool_input: {} }, true)
check.call('other tool', { tool_name: 'Read', tool_input: { file_path: 'README.md' } }, false)
check.call('alternate spelling', { toolName: 'run_terminal_command', toolInput: { command: 'git reset --hard' } }, true)
check.call('notebook path', { tool_name: 'NotebookEdit', tool_input: { notebook_path: 'example.ipynb' } }, false)

abort "Failed checks: #{failures.join(', ')}" unless failures.empty?
puts "#{passed} guard checks passed."
