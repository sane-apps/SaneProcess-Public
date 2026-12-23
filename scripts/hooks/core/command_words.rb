# frozen_string_literal: true

# Finds the commands a shell line really runs, so a guard can match the command
# word instead of text that only sits inside a quoted argument, a heredoc body
# or a comment (`git commit -m "use wrangler pages deploy"`, `grep "wrangler r2"`).
#
# SaneCommandWords.invocations(command, cwd:) returns one Invocation per simple
# command: name (basename of the command word, npx version stripped), word (the
# raw command word), args (unquoted), cwd (tracked through `cd`) and remote
# (true inside `ssh host ...`). It looks inside `bash -c '...'`, `ssh host
# '...'`, `eval`, `$(...)`, backticks and heredocs that a shell runs. A heredoc
# body is code when its opener line names a shell runner anywhere (`bash <<EOF`,
# `cat <<EOF | bash`, `cat > x.sh <<EOF && bash x.sh`); bodies fed to anything
# else (cat > notes.md) are data and are skipped. cd/pushd/popd are returned
# too, so a guard can tell that the line changes directory.
#
# strict: true raises ArgumentError on an unmatched quote (and re-raises any
# parse error); raise_errors: true only re-raises parse errors. By default a
# parse error returns [].
module SaneCommandWords
  Invocation = Struct.new(:name, :word, :args, :cwd, :remote, keyword_init: true)

  SHELLS = %w[sh bash zsh dash].freeze
  KEYWORDS = %w[if then else elif fi do done while until for in { } ! time case esac].freeze
  DIR_CHANGERS = %w[cd pushd popd].freeze
  # Wrapper -> option flags that take a value.
  WRAPPER_VALUE_FLAGS = {
    'sudo' => %w[-u -g -C -h -p -U -r -t -T],
    'doas' => %w[-u -C],
    'env' => %w[-u -C -S -P],
    'nice' => %w[-n],
    'nohup' => [],
    'command' => [],
    'exec' => %w[-a],
    'builtin' => [],
    'time' => [],
    'timeout' => %w[-k -s --kill-after --signal],
    'gtimeout' => %w[-k -s --kill-after --signal],
    'caffeinate' => %w[-t -w],
    'xargs' => %w[-I -J -L -n -P -R -S -s -E -d],
    'npx' => %w[-p --package -c --call],
    'bunx' => %w[-p --package],
    'corepack' => [],
    'arch' => %w[-arch -e -d],
    'taskpolicy' => %w[-c -d -g -t -l -p],
    'sandbox-exec' => %w[-f -n -p -D],
    'stdbuf' => %w[-i -o -e],
    'unbuffer' => [],
    'watch' => %w[-n],
    'xcrun' => %w[-sdk --sdk --toolchain],
    'script' => %w[-t -T]
  }.freeze
  # Wrappers whose first positional argument is not the command (a duration, a log file).
  DURATION_WRAPPERS = %w[timeout gtimeout script].freeze
  # Two-word runners: `pnpm dlx wrangler`, `npm exec wrangler`, `bun x wrangler`, `yarn run wrangler`.
  RUNNER_SUBCOMMANDS = {
    'pnpm' => %w[dlx exec run], 'yarn' => %w[dlx exec run], 'npm' => %w[exec x run run-script], 'bun' => %w[x run]
  }.freeze
  RUNNER_VALUE_FLAGS = %w[-C --dir --filter -F --cwd -w --workspace --prefix].freeze
  # `pnpm wrangler`, `yarn wrangler` and `bun wrangler` run a package bin directly.
  DIRECT_BIN_RUNNERS = %w[pnpm yarn bun].freeze
  # `node node_modules/.bin/wrangler`, `node .../wrangler.js`, `deno run x.ts`.
  SCRIPT_INTERPRETERS = %w[node nodejs deno bun tsx ts-node].freeze
  INTERPRETER_VALUE_FLAGS = %w[-r --require --import --loader -C --conditions --config].freeze
  SSH_VALUE_FLAGS = %w[-b -c -D -E -e -F -I -i -J -L -l -m -O -o -p -Q -R -S -W -w].freeze
  SSH_VALUE_LETTERS = %w[B b c D E e F I i J L l m O o p Q R S W w].freeze
  MAX_DEPTH = 4

  # A program that runs its text argument or its stdin as shell code. Quoted
  # text or a heredoc body handed to one of these is code; anywhere else
  # (cat > notes.md, echo, grep, git commit, python3 -) it is only text.
  # The name must stand alone, so `x.sh` or `~/scripts/sh/` does not count.
  SHELL_RUNNER = /(?:\A|[\s;&|(){}`'"])(?:\S*\/)?(?:bash|sh|zsh|dash|ksh|fish|ssh|eval|exec|source|sudo|su|tmux|screen|watch|xargs|parallel|osascript)(?=\z|[\s;&|)}'"])/.freeze
  SSH_WORD = /(?:\A|[\s;&|(){}`'"])(?:\S*\/)?ssh(?=\s)/.freeze
  # `<<<` is a here-string, not a heredoc, so it is not an opener.
  HEREDOC_OPEN = /(?<!<)<<(?!<)-?\s*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\1/.freeze

  module_function

  def invocations(command, cwd: nil, depth: 0, remote: false, strict: false, raise_errors: false)
    return [] if command.to_s.strip.empty? || depth > MAX_DEPTH

    cwd = File.expand_path(cwd || Dir.pwd)
    segments, nested, unbalanced = parse(command.to_s)
    raise ArgumentError, 'Unmatched quote' if strict && unbalanced

    opts = { strict: strict, raise_errors: raise_errors }
    result = []
    segments.each do |segment|
      inv = resolve(segment[:tokens], cwd, remote)
      if inv
        result << inv
        if DIR_CHANGERS.include?(inv.name)
          target = inv.args.find { |a| !a.start_with?('-') } || '~'
          cwd = expand(target, cwd) unless inv.name == 'popd' || target == '-'
        else
          result.concat(inner_invocations(inv, segment[:heredocs], cwd, depth, opts))
          runner_aliases(inv).each do |alias_inv|
            result << alias_inv
            result.concat(inner_invocations(alias_inv, [], cwd, depth, opts))
          end
        end
      end
      # Bodies a shell elsewhere on the opener line runs (`cat <<EOF | bash`).
      next if inv && stdin_runs_heredoc?(inv)

      segment[:heredocs].each do |doc|
        next unless doc[:runs]

        result.concat(invocations(doc[:body], cwd: doc[:remote] ? Dir.home : cwd, depth: depth + 1,
                                              remote: remote || doc[:remote], **opts))
      end
    end
    nested.each { |text| result.concat(invocations(text, cwd: cwd, depth: depth + 1, remote: remote, **opts)) }
    result
  rescue StandardError
    raise if strict || raise_errors

    []
  end

  # --- heredoc and quote helpers shared by the guards ------------------------

  # True when a heredoc opened on `opener` runs as shell code: the line names a
  # shell runner, or it ends in | && || or \ and the line after the body does.
  def heredoc_runs_code?(opener, after = nil, rest = nil)
    # One logical line: a backslash-newline continues the opener.
    opener = opener.to_s.gsub(/\\\r?\n/, ' ')
    line = opener
    line = "#{line} #{after}" if after && line.rstrip.match?(/(?:\||&&|\\)\z/)
    # `ssh host 'cat > note.md' <<EOF` only writes a note on the remote host; the remote command is not a shell
    # reading the body, so the ssh word alone does not make the body code.
    remote_note = remote_note_path(opener)
    return true if !remote_note && line.match?(SHELL_RUNNER)

    # Fail closed: a body written to a file is code when any LATER step in the same
    # command runs a shell or a script path (`cat > x.sh <<EOF ... EOF` then `bash x.sh`, `. x.sh` or `./x.sh`).
    return false if rest.nil?
    return true if rest.match?(SHELL_RUNNER) || rest.match?(LATER_SCRIPT_RUN) || rest.match?(LATER_INTERPRETER)

    # the file the heredoc writes is run later: as the command word, or after chmod +x (git add / cat of it is fine)
    target = remote_note || opener[/(?:>>?|\btee\s+(?:-a\s+)?)\s*["']?([^\s"'<>;&|]+)/, 1]
    return false if target.nil?

    # Fail closed: any later step that names the file counts as running it, unless that step's command only reads,
    # stages or removes files (an allowlist, not a list of every possible runner)
    names = [File.basename(target)]
    note = target.match?(NOTE_FILE)
    rest.split(/&&|\|\||[;\n|&()`]|\$\(/).any? do |seg|
      hit = names.select { |n| seg.include?(n) }
      next false if hit.empty?

      words = seg.strip.split(/\s+/)
      cmd = File.basename(words.first.to_s)
      next true if hit.any? { |n| seg.match?(/=\S*#{Regexp.escape(n)}/) } # passed as an option value (--pre=, -c x=)
      next !DATA_ONLY_GIT.include?(words[1]) if cmd == 'git'
      # A note (.md/.txt) may be moved or copied to another note path or into a folder (trailing /). No shell or
      # interpreter runs anywhere later (checked above). The copies are tracked: a later step that names one
      # faces the same allowlist.
      if note && NOTE_MOVE_COMMANDS.include?(cmd) && note_move_targets_only?(words.drop(1))
        names |= words.drop(1).reject { |a| a.start_with?('-') || a.end_with?('/') }.map { |a| File.basename(a) }
        next false
      end

      !DATA_ONLY_COMMANDS.include?(cmd)
    end
  end

  # The note path of `ssh [safe opts] host 'cat > n.md' <<EOF`, or nil. Only harmless ssh options count:
  # -o ProxyCommand / LocalCommand / Match exec and the like run a LOCAL command.
  def remote_note_path(opener)
    m = opener.match(SSH_NOTE_WRITE)
    return nil unless m && m[:path].match?(NOTE_FILE)
    return nil if m[:opts].to_s.match?(SHELL_RUNNER)

    opts = m[:opts].to_s.split(/\s+/).reject(&:empty?)
    until opts.empty?
      opt = opts.shift
      if opt == '-o'
        return nil unless SSH_SAFE_OPTION.match?(opts.shift.to_s)
      elsif opt.start_with?('-o')
        return nil unless SSH_SAFE_OPTION.match?(opt.delete_prefix('-o'))
      else
        return nil unless opt.match?(SSH_SAFE_FLAGS)
      end
    end
    m[:path]
  end

  # mv/cp operands: every non-option word is a note path or a folder ending in `/`.
  def note_move_targets_only?(args)
    paths = args.reject { |a| a.start_with?('-') }
    paths.length >= 2 && paths.all? { |p| p.match?(NOTE_FILE) || p.end_with?('/') }
  end
  NOTE_FILE = /\.(?:md|markdown|txt)["']?\z/i.freeze
  NOTE_MOVE_COMMANDS = %w[mv cp].freeze
  SSH_SAFE_OPTION = /\A(?:ConnectTimeout=\d+|BatchMode=(?:yes|no)|StrictHostKeyChecking=(?:yes|no|accept-new|ask|off)|
                      ServerAliveInterval=\d+|ServerAliveCountMax=\d+)\z/xi.freeze
  SSH_SAFE_FLAGS = /\A-[qTnx46Cv]+\z/.freeze
  # `ssh [opts] host 'cat > path'` or `'tee [-a] path [>/dev/null]'`, then the heredoc opener and nothing else.
  SSH_NOTE_WRITE = /\A\s*(?:\S*\/)?ssh\s+(?<opts>(?:-\S+\s+(?:[A-Za-z]+=\S+\s+)?)*)[\w.@-]+\s+(?<q>['"])\s*
                    (?:cat\s*>>?|tee\s+(?:-a\s+)?)\s*(?<path>[^\s'"<>;&|$`\\]+)(?:\s*>\s*\/dev\/null)?\s*\k<q>\s*
                    <<-?\s*(?<d>['"]?)[A-Za-z_][A-Za-z0-9_]*\k<d>\s*\z/x.freeze
  DATA_ONLY_COMMANDS = %w[cat less more head tail grep egrep fgrep wc diff cmp ls stat file md5 shasum trash
                          echo printf].freeze
  DATA_ONLY_GIT = %w[add diff status log show rm].freeze
  LATER_INTERPRETER =/(?:\A|[\s;&|(){}`])(?:\S*\/)?(?:python\d*(?:\.\d+)?|ruby|node|nodejs|deno|bun|perl|php|osascript|make|env)(?=\z|\s)/.freeze
  LATER_SCRIPT_RUN = %r{(?:\A|[\s;&|(){}])(?:\.\s+\S|\.{0,2}/\S+\.(?:sh|bash|zsh|command)\b|\./\S)}.freeze

  # Returns [[:code, text] | [:body, text]] in order. A body is kept only when
  # heredoc_runs_code? says a shell runs it; other bodies are dropped. An opener
  # inside a quoted string on its line is not an opener.
  # notes_only: drop a body only when its whole opener line is a plain note write with a quoted delimiter
  # (`cat > n.md <<'EOF'`, `tee n.md <<'EOF'`, the safe ssh form); every other body is kept, for a caller that
  # must fail closed (an interpreter on the opener, an unquoted body that runs $( ) or backticks).
  def heredoc_chunks(command, notes_only: false, openers: false)
    command = command.to_s
    chunks = []
    pos = 0
    search = 0
    while (m = HEREDOC_OPEN.match(command, search))
      line_start = logical_line_start(command, (command.rindex("\n", m.begin(0)) || -1) + 1)
      if inside_quotes?(command[line_start...m.begin(0)].gsub(/\\\r?\n/, ' '))
        search = m.end(0)
        next
      end
      body_start = command.index("\n", m.end(0))
      break unless body_start

      opener_line = command[line_start...body_start]
      close_m = /^[ \t]*#{Regexp.escape(m[2])}[ \t]*$/.match(command, body_start + 1)
      body_end = close_m ? close_m.begin(0) : command.length
      after = close_m && command[(close_m.end(0) + 1)..].to_s.lines.first
      chunks << [:code, command[pos..body_start]]
      rest = close_m ? command[close_m.end(0)..].to_s : ''
      runs = heredoc_runs_code?(opener_line, after, rest)
      if runs || (notes_only && !note_heredoc_opener?(opener_line))
        body = command[(body_start + 1)...body_end]
        chunks << (openers ? [:body, body, { opener: opener_line, runs: runs, rest: rest }] : [:body, body])
      end
      pos = body_end
      search = body_end
    end
    chunks << [:code, command[pos..].to_s]
    chunks
  end

  # Start of the logical line holding `line_start`: earlier lines that end in an unescaped backslash continue it.
  def logical_line_start(command, line_start)
    while line_start.positive?
      prev_start = (command.rindex("\n", line_start - 2) || -1) + 1
      prev = command[prev_start...(line_start - 1)].to_s.chomp("\r")
      break unless prev[/\\+\z/].to_s.length.odd?

      line_start = prev_start
    end
    line_start
  end

  # The command with heredoc data bodies removed; bodies a shell runs stay.
  def strip_inert_heredocs(command, notes_only: false)
    heredoc_chunks(command, notes_only: notes_only).map { |_kind, text| text }.join
  end

  # The opener line only writes the body, under a quoted delimiter, into a file that no shell reads as a script
  # (`cat > log.py <<'EOF'`). The shell expands nothing in such a body, so a `$` or a backtick there is the
  # file's own text (a price, a Ruby global, Markdown code), not a shell expansion. A .sh file, a file with no
  # extension, an unquoted delimiter or anything else on the opener line does not qualify.
  NON_SHELL_FILE = /\.(?:py|rb|js|mjs|cjs|ts|json|md|markdown|txt|ya?ml|toml|html?|css|csv|sql|swift)\z/i.freeze
  def non_shell_file_heredoc_path(opener)
    line = opener.to_s.gsub(/\\\r?\n/, ' ')
    m = line.match(LOCAL_NOTE_WRITE)
    return nil unless m

    path = (m[:p1] || m[:p2] || m[:p3]).to_s
    path.match?(NON_SHELL_FILE) ? path : nil
  end

  # How a data-file body (see non_shell_file_heredoc_path) is used by the rest of the command:
  #   :written      nothing later runs it: plain text.
  #   :interpreted  every later mention of the file is `python3|ruby|node <file>` and no shell runner or script run
  #                 follows: `$` and backticks in it are that language's text, not shell expansions.
  #   nil           not a data-file body, or run some other way (`bash x.py`, `. x.py`, `./x.py`): shell text.
  # `info` is the third element heredoc_chunks returns with openers: true.
  def data_file_body_use(info)
    path = info && non_shell_file_heredoc_path(info[:opener])
    return nil unless path
    return :written unless info[:runs]

    rest = info[:rest].to_s
    return nil if rest.match?(SHELL_RUNNER) || rest.match?(LATER_SCRIPT_RUN)

    name = Regexp.escape(File.basename(path))
    mentions = rest.scan(/#{name}/).length
    runs = rest.scan(/(?:\A|[\s;&|(])(?:python\d*(?:\.\d+)?|ruby|node)\s+(?:-[BIuOEsS]+\s+)*["']?(?:[^\s"';&|]*\/)?#{name}(?=\z|[\s"';&|)])/).length
    mentions.positive? && mentions == runs ? :interpreted : nil
  end

  # The opener line only writes the body into a .md/.txt note, with a quoted delimiter.
  def note_heredoc_opener?(opener)
    line = opener.to_s.gsub(/\\\r?\n/, ' ')
    if line.match?(/\A\s*(?:\S*\/)?ssh\s/)
      return !remote_note_path(line).nil? && line.match?(/<<-?\s*['"]/)
    end

    m = line.match(LOCAL_NOTE_WRITE)
    return false unless m

    (m[:p1] || m[:p2] || m[:p3]).to_s.match?(NOTE_FILE)
  end
  NOTE_PATH = %q{[^\s'"<>;&|$`\\(){}*?\[\]]+}
  QUOTED_DELIM = %q{<<-?\s*['"][A-Za-z_][A-Za-z0-9_]*['"]}
  LOCAL_NOTE_WRITE = /\A\s*(?:cat\s*>>?\s*(?<p1>#{NOTE_PATH})\s*#{QUOTED_DELIM}|
                       cat\s+#{QUOTED_DELIM}\s*>>?\s*(?<p2>#{NOTE_PATH})|
                       tee\s+(?:-a\s+)?(?<p3>#{NOTE_PATH})(?:\s*>\s*\/dev\/null)?\s*#{QUOTED_DELIM})\s*\z/x.freeze

  # Empties closed quoted strings unless the text before them in the same
  # shell step names a shell runner (`bash -c '...'`, `ssh host '...'`).
  # Double-quoted text holding $( or a backtick is kept: the shell runs it.
  # An unclosed quote is left as is.
  def strip_inert_quotes(code)
    out = +''
    seg_start = 0
    i = 0
    while i < code.length
      ch = code[i]
      if ch == '\\'
        out << code[i, 2].to_s
        i += 2
        next
      end
      if ch == "'" || ch == '"'
        close = ch == "'" ? code.index("'", i + 1) : closing_double_quote(code, i + 1)
        unless close
          out << code[i..]
          break
        end
        content = code[(i + 1)...close]
        keep = out[seg_start..].to_s.match?(SHELL_RUNNER) ||
               (ch == '"' && content.match?(/\$\(|`/))
        out << ch << (keep ? content : '') << ch
        i = close + 1
        next
      end
      out << ch
      seg_start = out.length if ";&|\n(){}".include?(ch)
      i += 1
    end
    out
  end

  def closing_double_quote(code, from)
    j = from
    while j < code.length
      return j if code[j] == '"'

      j += code[j] == '\\' ? 2 : 1
    end
    nil
  end

  # True when `prefix` (text on one line) ends inside a quoted string.
  def inside_quotes?(prefix)
    quote = nil
    i = 0
    while i < prefix.length
      c = prefix[i]
      if quote == "'"
        quote = nil if c == "'"
      elsif c == '\\'
        i += 1
      elsif quote == '"'
        quote = nil if c == '"'
      elsif c == "'" || c == '"'
        quote = c
      end
      i += 1
    end
    !quote.nil?
  end

  # True when any real command in the line is `name` (basename match).
  def invokes?(command, name, cwd: nil)
    invocations(command, cwd: cwd).any? { |inv| inv.name == name }
  end

  def expand(path, cwd)
    text = path.to_s.gsub(/\$\{?HOME\}?/, Dir.home)
    tmp = ENV['TMPDIR'].to_s
    text = text.gsub(/\$\{?TMPDIR\}?/, tmp.chomp('/')) unless tmp.empty?
    File.expand_path(text, cwd)
  rescue StandardError
    path.to_s
  end

  # Value of `--flag value` or `--flag=value` in an argument list.
  def flag_value(args, *flags)
    flags.each do |flag|
      args.each_with_index do |arg, i|
        return args[i + 1] if arg == flag && args[i + 1]
        return arg[(flag.length + 1)..] if arg.start_with?("#{flag}=")
      end
    end
    nil
  end

  # --- internals -------------------------------------------------------------

  def inner_invocations(inv, heredocs, cwd, depth, opts)
    texts = []
    remote = inv.remote
    bodies = heredocs.map { |doc| doc[:body] }
    if SHELLS.include?(inv.name)
      idx = inv.args.index { |a| a.match?(/\A-[a-zA-Z]*c[a-zA-Z]*\z/) }
      if idx && inv.args[idx + 1]
        texts << inv.args[idx + 1]
      elsif stdin_runs_heredoc?(inv)
        texts.concat(bodies)
      end
    elsif inv.name == 'ssh'
      remote_args = ssh_remote(inv.args)
      texts.concat(remote_args.empty? ? bodies : [remote_args.join(' ')])
      cwd = Dir.home
      remote = true
    elsif inv.name == 'eval'
      texts << inv.args.join(' ')
    elsif inv.name == 'npx' && (call = flag_value(inv.args, '-c', '--call'))
      texts << call
    end
    texts.flat_map { |text| invocations(text, cwd: cwd, depth: depth + 1, remote: remote, **opts) }
  end

  # A shell with no script argument, or ssh with no remote command, runs its stdin.
  def stdin_runs_heredoc?(inv)
    if SHELLS.include?(inv.name)
      inv.args.none? { |a| !a.start_with?('-') }
    elsif inv.name == 'ssh'
      ssh_remote(inv.args).empty?
    else
      false
    end
  end

  # Extra readings of a launcher line, so `pnpm wrangler deploy`, `bun wrangler`
  # and `node node_modules/.bin/wrangler deploy` also count as `wrangler`.
  def runner_aliases(inv)
    out = []
    if DIRECT_BIN_RUNNERS.include?(inv.name)
      j = skip_flags(inv.args, 0, RUNNER_VALUE_FLAGS)
      word = inv.args[j]
      out << Invocation.new(name: normalize(word), word: word, args: inv.args[(j + 1)..] || [], cwd: inv.cwd, remote: inv.remote) if word
    end
    if SCRIPT_INTERPRETERS.include?(inv.name)
      j = skip_flags(inv.args, 0, INTERPRETER_VALUE_FLAGS)
      j = skip_flags(inv.args, j + 1, INTERPRETER_VALUE_FLAGS) if inv.name == 'deno' && inv.args[j] == 'run'
      script = inv.args[j]
      if script
        name = normalize(File.basename(script).sub(/\.(?:[cm]?js|[cm]?ts)\z/, ''))
        out << Invocation.new(name: name, word: script, args: inv.args[(j + 1)..] || [], cwd: inv.cwd, remote: inv.remote)
      end
    end
    out.reject { |a| a.name == inv.name }
  end

  def skip_flags(args, i, value_flags)
    while i < args.length && args[i].start_with?('-') && args[i].length > 1
      return i + 1 if args[i] == '--'

      i += value_flags.include?(args[i]) ? 2 : 1
    end
    i
  end

  def ssh_remote(args)
    i = 0
    while i < args.length && args[i].start_with?('-')
      arg = args[i]
      i += if SSH_VALUE_FLAGS.include?(arg) || (arg.length > 2 && SSH_VALUE_LETTERS.include?(arg[-1]) && !arg.include?('='))
             2
           else
             1
           end
    end
    args[(i + 1)..] || []
  end

  def resolve(tokens, cwd, remote = false)
    i = 0
    loop do
      return nil if i >= tokens.length

      token = tokens[i]
      if token.match?(/\A[A-Za-z_]\w*=/) || KEYWORDS.include?(token)
        i += 1
        next
      end
      if token == 'function'
        i += 2
        next
      end

      base = File.basename(token)
      if WRAPPER_VALUE_FLAGS.key?(base)
        i = skip_wrapper(tokens, i + 1, base)
        next
      end
      if RUNNER_SUBCOMMANDS.key?(base)
        j = skip_flags(tokens, i + 1, RUNNER_VALUE_FLAGS)
        if RUNNER_SUBCOMMANDS[base].include?(tokens[j])
          i = skip_wrapper(tokens, j + 1, 'npx')
          next
        end
      end
      break
    end

    word = tokens[i]
    Invocation.new(name: normalize(word), word: word, args: tokens[(i + 1)..] || [], cwd: cwd, remote: remote)
  end

  def skip_wrapper(tokens, i, wrapper)
    value_flags = WRAPPER_VALUE_FLAGS.fetch(wrapper, [])
    duration_pending = DURATION_WRAPPERS.include?(wrapper)
    while i < tokens.length
      token = tokens[i]
      if token == '--'
        i += 1
        break
      elsif token.start_with?('-') && token.length > 1
        i += value_flags.include?(token) ? 2 : 1
      elsif wrapper == 'env' && token.match?(/\A[A-Za-z_]\w*=/)
        i += 1
      elsif duration_pending
        duration_pending = false
        i += 1
      else
        break
      end
    end
    i
  end

  # `wrangler@4.152.0` -> wrangler, `@cloudflare/wrangler@3` -> wrangler, `/usr/bin/curl` -> curl.
  def normalize(word)
    File.basename(word.to_s).sub(/(?<=.)@[^@]*\z/, '')
  end

  # Quote-aware split into simple commands. Returns [segments, nested_texts, unbalanced].
  # Each segment is { tokens: [...], heredocs: [{ body:, runs:, remote: }, ...] }.
  # A substitution (`$(...)`, backticks) stays in its word as a marker.
  def parse(text)
    segments = []
    nested = []
    tokens = []
    heredocs = []
    pending = []
    word = nil
    skip_next = false
    unbalanced = false
    line_start = 0
    i = 0
    s = text

    push_word = lambda do
      unless word.nil?
        tokens << word unless skip_next
        skip_next = false
      end
      word = nil
    end
    finish = lambda do
      push_word.call
      segments << { tokens: tokens, heredocs: heredocs } unless tokens.empty? && heredocs.empty?
      tokens = []
      heredocs = []
    end

    while i < s.length
      c = s[i]
      case c
      when '\\'
        if s[i + 1] == "\n"
          i += 2
        else
          word = (word || +'') << s[i + 1].to_s
          i += 2
        end
      when "'"
        j = s.index("'", i + 1)
        unbalanced ||= j.nil?
        j ||= s.length
        word = (word || +'') << s[(i + 1)...j].to_s
        i = j + 1
      when '"'
        j = i + 1
        buf = +''
        while j < s.length && s[j] != '"'
          if s[j] == '\\' && j + 1 < s.length
            buf << s[j + 1]
            j += 2
          elsif s[j] == '$' && s[j + 1] == '('
            k = matching_paren(s, j + 1)
            unbalanced ||= k >= s.length
            nested << s[(j + 2)...k].to_s
            buf << s[j..k].to_s
            j = k + 1
          elsif s[j] == '`'
            k = s.index('`', j + 1)
            unbalanced ||= k.nil?
            k ||= s.length
            nested << s[(j + 1)...k].to_s
            buf << '`...`'
            j = k + 1
          else
            buf << s[j]
            j += 1
          end
        end
        unbalanced ||= j >= s.length
        word = (word || +'') << buf
        i = j + 1
      when '$'
        if s[i + 1] == '('
          k = matching_paren(s, i + 1)
          unbalanced ||= k >= s.length
          nested << s[(i + 2)...k].to_s
          word = (word || +'') << '$(...)'
          i = k + 1
        else
          word = (word || +'') << c
          i += 1
        end
      when '`'
        k = s.index('`', i + 1)
        unbalanced ||= k.nil?
        k ||= s.length
        nested << s[(i + 1)...k].to_s
        word = (word || +'') << '`...`'
        i = k + 1
      when '#'
        if word.nil?
          i = s.index("\n", i) || s.length
        else
          word << c
          i += 1
        end
      when '<', '>'
        if c == '<' && s[i + 1] == '<' && s[i + 2] != '<'
          push_word.call
          j = i + 2
          dash = s[j] == '-'
          j += 1 if dash
          j += 1 while s[j] == ' ' || s[j] == "\t"
          delim = +''
          while j < s.length && !s[j].match?(/[\s;&|<>()]/)
            delim << s[j] unless %w[' "].include?(s[j])
            j += 1
          end
          pending << [delim, dash, heredocs]
          i = j
        else
          push_word.call
          i += 1
          i += 1 while s[i] == '>' || s[i] == '&' || s[i] == '<'
          skip_next = true
        end
      when "\n"
        finish.call
        opener_line = s[line_start...i]
        i += 1
        docs = pending.map do |delim, dash, owner|
          body = +''
          while i < s.length
            line_end = s.index("\n", i) || s.length
            line = s[i...line_end]
            i = line_end + 1
            break if (dash ? line.sub(/\A\t+/, '') : line).strip == delim

            body << line << "\n"
          end
          [owner, body]
        end
        after = s[i..].to_s.lines.first
        docs.each do |owner, body|
          owner << { body: body, runs: heredoc_runs_code?(opener_line, after, s[i..].to_s), remote: opener_line.match?(SSH_WORD) }
        end
        pending = []
        line_start = i
      when ';', '&', '|', '(', ')'
        finish.call
        i += 1
      when ' ', "\t", "\r"
        push_word.call
        i += 1
      else
        word = (word || +'') << c
        i += 1
      end
    end
    finish.call
    [segments, nested, unbalanced]
  end

  # Index of the `)` closing the `(` at open_idx, skipping quoted text and
  # heredoc bodies (`$(cat <<'EOF' ... it's ... EOF\n)`), or s.length.
  def matching_paren(s, open_idx)
    depth = 0
    pending = []
    j = open_idx
    while j < s.length
      case s[j]
      when '('
        depth += 1
      when ')'
        depth -= 1
        return j if depth.zero?
      when '\\'
        j += 1
      when "'"
        j = s.index("'", j + 1) || s.length
      when '"'
        j = closing_double_quote(s, j + 1) || s.length
      when '<'
        if s[j - 1] != '<' && (m = /\A<<(?!<)(-?)\s*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\2/.match(s[j..]))
          pending << [m[3], m[1] == '-']
          j += m[0].length - 1
        end
      when "\n"
        pending.each do |delim, dash|
          while j < s.length
            line_end = s.index("\n", j + 1) || s.length
            line = s[(j + 1)...line_end]
            j = line_end
            break if (dash ? line.sub(/\A\t+/, '') : line).strip == delim
          end
        end
        pending = []
      end
      j += 1
    end
    s.length
  end
end
