#!/usr/bin/env ruby
# frozen_string_literal: true

# One project-scoped PreToolUse check. Parse the proposed operation as data.
# Do not execute commands, read project files, start network clients or log input.
require_relative 'hooks/core/hook_payload'
require_relative 'hooks/core/command_words'

module SaneGuard
  module_function

  GIT_VALUE_OPTIONS = %w[-C -c --exec-path --git-dir --work-tree --namespace --super-prefix --config-env].freeze
  PROTECTED_DIRS = %w[.git .ssh .gnupg].freeze
  PROTECTED_FILES = %w[id_rsa id_ed25519 id_ecdsa].freeze

  def edit_reason(path)
    return 'Missing edit path.' if path.empty?

    parts = path.split('/')
    file = parts.last.to_s
    if (parts & PROTECTED_DIRS).any? || PROTECTED_FILES.include?(file) ||
       (file.match?(/\A\.env(?:\.|\z)/) && !file.match?(/\.(?:example|sample|template)\z/)) ||
       file.match?(/\.(?:key|p12|pfx)\z/i)
      return 'This edit targets local credentials or Git internals. Use a sample file or the project’s approved workflow.'
    end
    nil
  end

  # A message or an exclusion pattern can look like a Git option.
  def git_options(command, rest)
    values = case command
             when 'commit' then %w[-m --message -F --file -C -c --author --date --trailer]
             when 'merge' then %w[-m --message -F --file]
             when 'push' then %w[-o --push-option --repo --receive-pack --exec]
             when 'clean' then %w[-e --exclude]
             else []
             end
    options = []
    i = 0
    while i < rest.length && rest[i] != '--'
      arg = rest[i]
      options << arg if arg.start_with?('-')
      i += values.include?(arg) ? 2 : 1
    end
    options
  end

  def git_reason(args)
    # Options before the subcommand can take separate arguments, e.g. git -C dir status.
    i = 0
    while i < args.size && args[i].start_with?('-')
      option = args[i]
      value = GIT_VALUE_OPTIONS.include?(option) ? args[i + 1].to_s : option.sub(/\A(?:-c|--config-env=)/, '')
      return 'Keep Git hooks enabled. Fix the failing check.' if value.match?(/\Acore\.hookspath=/i)

      i += GIT_VALUE_OPTIONS.include?(option) ? 2 : 1
    end
    command = args[i]
    rest = args.drop(i + 1)
    opts = git_options(command, rest)
    case command
    when 'commit', 'merge', 'rebase', 'push', 'am'
      if opts.include?('--no-verify') || (command == 'commit' && opts.any? { |a| a.match?(/\A-[asqvepi]*n/) })
        return 'Keep Git hooks enabled. Fix the failing check.'
      end
      return unless command == 'push'
      return if opts.any? { |a| a == '--dry-run' || a.match?(/\A-[vqfud]*n/) }

      force = opts.any? { |a| a.match?(/\A(?:--force(?:-with-lease(?:=.*)?)?|--mirror)\z|\A-[vqud]*f/) }
      if force || rest.any? { |arg| arg.start_with?('+') }
        return 'A forced push can replace remote history. Inspect the divergence and use a normal push.'
      end
    when 'reset'
      return 'A hard reset can discard edits. Inspect the diff and preserve the work first.' if opts.include?('--hard')
    when 'clean'
      flags = opts.grep(/\A-[^-]/).join
      if (flags.include?('f') || opts.include?('--force')) && !(flags.include?('n') || opts.include?('--dry-run'))
        return 'Git clean can delete untracked work. Preview the paths with git clean -n first.'
      end
    end
    nil
  end

  def shell_reason(command, cwd)
    return 'Missing shell command.' if command.strip.empty?

    SaneCommandWords.invocations(command, cwd: cwd, strict: true).each do |inv|
      case inv.name
      when 'git'
        reason = git_reason(inv.args)
        return reason if reason
      when 'rm'
        flags = inv.args.take_while { |arg| arg != '--' }
        if flags.any? { |arg| arg == '--recursive' || arg.match?(/\A-[a-zA-Z]*[rR]/) }
          return 'Recursive removal can lose a directory tree. Inspect the scope and use a recoverable move.'
        end
      end
    end
    nil
  end

  def check(raw)
    input = JSON.parse(raw)
    return 'Expected an object from the hook.' unless input.is_a?(Hash)

    event = SaneHookPayload.parse(input)
    name = event.fetch('tool_name')
    return 'Missing tool name.' if name.empty?
    args = event.fetch('tool_input')
    if SaneHookPayload.shell?(name)
      command = args['command'] || args['CommandLine'] || input['command'] || input['CommandLine']
      command ||= args['cmd'] || input['cmd'] if name == 'exec_command'
      return 'Expected a command string.' unless command.is_a?(String)

      return shell_reason(command, event['cwd'])
    end
    if SaneHookPayload.edit?(name)
      path = args['notebook_path'] if name == 'NotebookEdit'
      path ||= args['file_path'] || args['path'] || args['Path'] || args['filePath'] ||
               args['target_file'] || args['target_notebook']
      return 'Expected an edit path.' unless path.is_a?(String)

      return edit_reason(path)
    end

    nil
  rescue JSON::ParserError, ArgumentError, TypeError, KeyError
    'Could not parse this request. Check the tool input and try a simpler command.'
  end
end

if $PROGRAM_NAME == __FILE__
  begin
    message = SaneGuard.check($stdin.read)
    if message
      warn "SaneProcess blocked this action. #{message}"
      exit 2
    end
  rescue StandardError
    warn 'SaneProcess could not check this request. Check the installed files before continuing.'
    exit 2
  end
end
