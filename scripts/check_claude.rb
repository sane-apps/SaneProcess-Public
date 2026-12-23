# frozen_string_literal: true

# Validate only the trusted source guard. Never execute a project's hook or config.
require_relative 'guard'

def stop(message)
  warn "SaneProcess: #{message}"
  exit 1
end

class UniqueKeys < Hash
  def []=(key, value)
    stop('Duplicate key in Claude settings. Resolve it before installation.') if key?(key)
    super
  end
end

def settings(path)
  stop('Claude settings must be a regular file under 1 MiB.') if File.size(path) >= 1_048_576
  data = JSON.parse(File.read(path), object_class: UniqueKeys)
  stop('Claude settings must contain a JSON object.') unless data.is_a?(Hash)
  stop('Claude hooks are disabled in this project. Review that choice before setup.') if data['disableAllHooks']
  data
rescue JSON::ParserError, SystemCallError
  stop('Cannot read the Claude settings as JSON. No project commands were run.')
end

def registrations(data)
  hooks = data.fetch('hooks', {})
  stop('Expected a hooks object in the Claude settings.') unless hooks.is_a?(Hash)
  entries = hooks.fetch('PreToolUse', [])
  unless entries.is_a?(Array) && entries.all? { |e| e.is_a?(Hash) && e['hooks'].is_a?(Array) }
    stop('Expected a list of PreToolUse rules with hooks in the Claude settings.')
  end
  entries
end

def check_registration(template, actual)
  expected = registrations(settings(template))
  rule = expected.first
  unless expected.length == 1 && rule['hooks'].length == 1 &&
         rule['matcher'] == '^(Bash|Write|Edit|MultiEdit|NotebookEdit)$' &&
         rule['hooks'].first == { 'type' => 'command', 'timeout' => 5,
                                   'command' => 'ruby --disable-gems "${CLAUDE_PROJECT_DIR:?}"/.claude/saneprocess/guard.rb' }
    stop('The supplied hook template is incomplete. Use a clean copy of SaneProcess.')
  end
  return unless actual

  entries = registrations(settings(actual))
  ours = entries.select do |entry|
    entry['hooks'].any? { |hook| hook.is_a?(Hash) && hook['command'].to_s.include?('saneprocess/guard.rb') }
  end
  return if ours == expected

  stop("Keeping existing Claude settings. Merge one PreToolUse entry from #{template} and rerun setup, or choose --client generic.")
end

check_registration(ARGV.fetch(0), ARGV[1])
allowed = SaneGuard.check('{"tool_name":"Bash","tool_input":{"command":"pwd"}}')
denied = SaneGuard.check('{"tool_name":"Bash","tool_input":{"command":"git reset --hard"}}')
stop('The source guard failed its self-check.') unless allowed.nil? && denied&.include?('hard reset')
