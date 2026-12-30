/**
 * Pure-TypeScript, zero-eval, CSP-safe sandboxed JavaScript interpreter for <<<FIGURE3D>>> programs.
 * Runs without `eval` or `new Function`, so WebView2 / Tauri `script-src 'self'` CSP is never violated.
 */

type TokKind = 'num' | 'str' | 'tmpl' | 'lit' | 'id' | 'kw' | 'op' | 'punc' | 'eof'

interface TemplatePart {
  raw: string
  isExpr: boolean
}

interface Token {
  kind: TokKind
  value: string
  numValue?: number
  litValue?: unknown
  tmplParts?: TemplatePart[]
  lineBefore: boolean
  pos: number
}

const KEYWORDS = new Set([
  'const', 'let', 'var', 'function', 'return', 'if', 'else', 'for', 'of', 'in',
  'while', 'do', 'switch', 'case', 'default', 'break', 'continue', 'try', 'catch',
  'finally', 'throw', 'new', 'typeof', 'void', 'true', 'false', 'null',
])

const MULTI_OPS = [
  '>>>=', '===', '!==', '>>>', '<<=', '>>=', '**=', '&&=', '||=', '??=', '...',
  '=>', '?.', '??', '&&', '||', '**', '++', '--', '<=', '>=', '==', '!=',
  '<<', '>>', '+=', '-=', '*=', '/=', '%=',
]

const SINGLE_OPS = new Set(['+', '-', '*', '/', '%', '<', '>', '=', '!', '&', '|', '^', '~', '?'])
const PUNCTS = new Set(['(', ')', '{', '}', '[', ']', ',', ';', ':', '.'])

const FORBIDDEN_PROPS = new Set(['__proto__', 'prototype', 'constructor'])
const SAFE_CONSTRUCTORS = new Set<unknown>([Array, Set, Map])

function readTemplateLiteral(src: string, startIdx: number): { parts: TemplatePart[]; nextIdx: number } {
  let i = startIdx + 1 // skip opening `
  const parts: TemplatePart[] = []
  let text = ''
  while (i < src.length) {
    const ch = src[i]
    if (ch === '`') {
      if (text || parts.length === 0) parts.push({ raw: text, isExpr: false })
      return { parts, nextIdx: i + 1 }
    }
    if (ch === '\\') {
      i++
      if (i >= src.length) break
      const esc = src[i]
      if (esc === 'n') text += '\n'
      else if (esc === 'r') text += '\r'
      else if (esc === 't') text += '\t'
      else if (esc === '0') text += '\0'
      else text += esc
      i++
      continue
    }
    if (ch === '$' && src[i + 1] === '{') {
      if (text) {
        parts.push({ raw: text, isExpr: false })
        text = ''
      }
      i += 2
      const exprStart = i
      let depth = 1
      while (i < src.length && depth > 0) {
        const c = src[i]
        if (c === '{') depth++
        else if (c === '}') depth--
        else if (c === '"' || c === "'") {
          const q = c
          i++
          while (i < src.length && src[i] !== q) {
            if (src[i] === '\\') i++
            i++
          }
        } else if (c === '`') {
          const nested = readTemplateLiteral(src, i)
          i = nested.nextIdx - 1
        } else if (c === '/' && src[i + 1] === '/') {
          while (i < src.length && src[i] !== '\n') i++
        } else if (c === '/' && src[i + 1] === '*') {
          i += 2
          while (i < src.length && !(src[i] === '*' && src[i + 1] === '/')) i++
          i++
        }
        if (depth > 0) i++
      }
      if (depth !== 0) throw new SyntaxError('Unterminated template expression')
      parts.push({ raw: src.slice(exprStart, i), isExpr: true })
      i++ // skip closing }
      continue
    }
    text += ch
    i++
  }
  throw new SyntaxError('Unterminated template literal')
}

function tokenize(src: string): Token[] {
  const tokens: Token[] = []
  let i = 0
  let lineBefore = false
  const n = src.length

  while (i < n) {
    const ch = src[i]
    if (ch === '\n' || ch === '\r') {
      lineBefore = true
      i++
      continue
    }
    if (ch === ' ' || ch === '\t' || ch === '\v' || ch === '\f') {
      i++
      continue
    }
    if (ch === '/' && src[i + 1] === '/') {
      i += 2
      while (i < n && src[i] !== '\n' && src[i] !== '\r') i++
      continue
    }
    if (ch === '/' && src[i + 1] === '*') {
      i += 2
      while (i < n && !(src[i] === '*' && src[i + 1] === '/')) {
        if (src[i] === '\n' || src[i] === '\r') lineBefore = true
        i++
      }
      if (i >= n) throw new SyntaxError('Unterminated block comment')
      i += 2
      continue
    }

    const pos = i

    if (ch === '"' || ch === "'") {
      const q = ch
      i++
      let out = ''
      while (i < n && src[i] !== q) {
        if (src[i] === '\\') {
          i++
          if (i >= n) throw new SyntaxError('Unterminated string literal')
          const esc = src[i]
          if (esc === 'n') out += '\n'
          else if (esc === 'r') out += '\r'
          else if (esc === 't') out += '\t'
          else if (esc === '0') out += '\0'
          else out += esc
          i++
        } else if (src[i] === '\n' || src[i] === '\r') {
          throw new SyntaxError('Unterminated string literal')
        } else {
          out += src[i]
          i++
        }
      }
      if (i >= n) throw new SyntaxError('Unterminated string literal')
      i++
      tokens.push({ kind: 'str', value: out, lineBefore, pos })
      lineBefore = false
      continue
    }

    if (ch === '`') {
      const { parts, nextIdx } = readTemplateLiteral(src, i)
      i = nextIdx
      tokens.push({ kind: 'tmpl', value: '`...`', tmplParts: parts, lineBefore, pos })
      lineBefore = false
      continue
    }

    if ((ch >= '0' && ch <= '9') || (ch === '.' && i + 1 < n && src[i + 1] >= '0' && src[i + 1] <= '9')) {
      const start = i
      if (ch === '0' && (src[i + 1] === 'x' || src[i + 1] === 'X')) {
        i += 2
        while (i < n && /[0-9a-fA-F_]/.test(src[i])) i++
      } else {
        while (i < n && /[0-9_]/.test(src[i])) i++
        if (src[i] === '.' && src[i + 1] !== '.') {
          i++
          while (i < n && /[0-9_]/.test(src[i])) i++
        }
        if (src[i] === 'e' || src[i] === 'E') {
          i++
          if (src[i] === '+' || src[i] === '-') i++
          while (i < n && /[0-9_]/.test(src[i])) i++
        }
      }
      const rawNum = src.slice(start, i).replace(/_/g, '')
      tokens.push({ kind: 'num', value: rawNum, numValue: Number(rawNum), lineBefore, pos })
      lineBefore = false
      continue
    }

    if (/[a-zA-Z_$]/.test(ch)) {
      const start = i
      i++
      while (i < n && /[a-zA-Z0-9_$]/.test(src[i])) i++
      const word = src.slice(start, i)
      tokens.push({ kind: KEYWORDS.has(word) ? 'kw' : 'id', value: word, lineBefore, pos })
      lineBefore = false
      continue
    }

    let matchedOp = ''
    for (const op of MULTI_OPS) {
      if (src.startsWith(op, i)) {
        matchedOp = op
        break
      }
    }
    if (matchedOp) {
      i += matchedOp.length
      tokens.push({
        kind: matchedOp === '...' || matchedOp === '?.' ? 'punc' : 'op',
        value: matchedOp,
        lineBefore,
        pos,
      })
      lineBefore = false
      continue
    }

    if (ch === '/' && src[i + 1] !== '/' && src[i + 1] !== '*') {
      const prevTok = tokens[tokens.length - 1]
      const canStartRegex =
        !prevTok ||
        prevTok.kind === 'op' ||
        (prevTok.kind === 'punc' && prevTok.value !== ')' && prevTok.value !== ']') ||
        (prevTok.kind === 'kw' && /^(return|typeof|void|delete|throw|in|of|instanceof|new|case|else)$/.test(prevTok.value))
      if (canStartRegex) {
        let j = i + 1
        let inClass = false
        let closed = false
        while (j < n && src[j] !== '\n' && src[j] !== '\r') {
          if (src[j] === '\\') {
            j += 2
            continue
          }
          if (src[j] === '[') inClass = true
          else if (src[j] === ']') inClass = false
          else if (src[j] === '/' && !inClass) {
            closed = true
            j++
            break
          }
          j++
        }
        if (closed) {
          const pattern = src.slice(i + 1, j - 1)
          const flagStart = j
          while (j < n && /[a-z]/i.test(src[j])) j++
          const flags = src.slice(flagStart, j)
          try {
            const reVal = new RegExp(pattern, flags)
            tokens.push({ kind: 'lit', value: src.slice(i, j), numValue: undefined, lineBefore, pos })
            ;(tokens[tokens.length - 1] as Token & { litValue?: unknown }).litValue = reVal
            i = j
            lineBefore = false
            continue
          } catch {
            // fall through to division operator if invalid regex
          }
        }
      }
    }

    if (SINGLE_OPS.has(ch)) {
      i++
      tokens.push({ kind: 'op', value: ch, lineBefore, pos })
      lineBefore = false
      continue
    }

    if (PUNCTS.has(ch)) {
      i++
      tokens.push({ kind: 'punc', value: ch, lineBefore, pos })
      lineBefore = false
      continue
    }

    throw new SyntaxError(`Unexpected character '${ch}'`)
  }

  tokens.push({ kind: 'eof', value: '', lineBefore: true, pos: n })
  return tokens
}

// ------------------------------------------------------------------ AST Types

type Pattern =
  | { type: 'IdPat'; name: string }
  | { type: 'ArrayPat'; elements: Array<Pattern | null>; rest: Pattern | null; defaults: Array<Expr | null> }
  | { type: 'ObjectPat'; props: Array<{ key: string; target: Pattern; defaultVal: Expr | null }>; rest: string | null }
  | { type: 'AssignPat'; left: Pattern; right: Expr }

interface ParamSpec {
  pat: Pattern
  defaultVal: Expr | null
  rest: boolean
}

type Stmt =
  | { type: 'Block'; body: Stmt[] }
  | { type: 'Empty' }
  | { type: 'VarDecl'; kind: 'const' | 'let' | 'var'; decls: Array<{ pat: Pattern; init: Expr | null }> }
  | { type: 'FuncDecl'; name: string; params: ParamSpec[]; body: Stmt[] }
  | { type: 'Return'; arg: Expr | null }
  | { type: 'If'; test: Expr; cons: Stmt; alt: Stmt | null }
  | { type: 'For'; init: Stmt | Expr | null; test: Expr | null; update: Expr | null; body: Stmt }
  | { type: 'ForOf'; kind: 'const' | 'let' | 'var' | null; pat: Pattern; iter: Expr; body: Stmt; isIn: boolean }
  | { type: 'While'; test: Expr; body: Stmt }
  | { type: 'DoWhile'; body: Stmt; test: Expr }
  | { type: 'Switch'; disc: Expr; cases: Array<{ test: Expr | null; body: Stmt[] }> }
  | { type: 'Break' }
  | { type: 'Continue' }
  | { type: 'Try'; block: Stmt[]; catchParam: Pattern | null; catchBlock: Stmt[] | null; finalBlock: Stmt[] | null }
  | { type: 'Throw'; arg: Expr }
  | { type: 'ExprStmt'; expr: Expr }

type Expr =
  | { type: 'Lit'; value: unknown }
  | { type: 'Id'; name: string }
  | { type: 'Template'; parts: Array<{ str?: string; expr?: Expr }> }
  | { type: 'ArrayLit'; items: Array<{ expr: Expr; spread: boolean } | null> }
  | { type: 'ObjectLit'; props: Array<{ key?: Expr; keyName?: string; computed?: boolean; value: Expr; spread?: boolean }> }
  | { type: 'Arrow'; params: ParamSpec[]; body: Expr | Stmt[] }
  | { type: 'FuncExpr'; name: string | null; params: ParamSpec[]; body: Stmt[] }
  | { type: 'Seq'; exprs: Expr[] }
  | { type: 'Assign'; op: string; left: Expr; right: Expr }
  | { type: 'Ternary'; test: Expr; cons: Expr; alt: Expr }
  | { type: 'Bin'; op: string; left: Expr; right: Expr }
  | { type: 'Unary'; op: string; arg: Expr }
  | { type: 'Update'; op: '++' | '--'; arg: Expr; prefix: boolean }
  | { type: 'Member'; obj: Expr; prop: Expr | string; computed: boolean; optional: boolean }
  | { type: 'Call'; callee: Expr; args: Array<{ expr: Expr; spread: boolean }>; optional: boolean }
  | { type: 'New'; callee: Expr; args: Array<{ expr: Expr; spread: boolean }> }

const STMT_START_KEYWORDS = new Set([
  'const', 'let', 'var', 'function', 'return', 'if', 'for', 'while', 'do', 'switch', 'break', 'continue', 'try', 'throw',
])

class Parser {
  private tokens: Token[]
  private idx = 0

  constructor(tokens: Token[]) {
    this.tokens = tokens
  }

  private peek(offset = 0): Token {
    return this.tokens[Math.min(this.tokens.length - 1, this.idx + offset)]
  }

  private next(): Token {
    const t = this.peek()
    if (this.idx < this.tokens.length - 1) this.idx++
    return t
  }

  private match(kind: TokKind, value?: string): boolean {
    const t = this.peek()
    return t.kind === kind && (value === undefined || t.value === value)
  }

  private eat(kind: TokKind, value?: string): Token {
    const t = this.peek()
    if (t.kind !== kind || (value !== undefined && t.value !== value)) {
      throw new SyntaxError(`Unexpected token '${t.value || 'EOF'}'`)
    }
    return this.next()
  }

  private eatSemi(): void {
    if (this.match('punc', ';')) {
      this.next()
      return
    }
    const t = this.peek()
    if (
      t.kind === 'eof' ||
      t.value === '}' ||
      t.lineBefore ||
      t.kind === 'id' ||
      (t.kind === 'kw' && STMT_START_KEYWORDS.has(t.value))
    ) {
      return
    }
    throw new SyntaxError(`Expected ';' before '${t.value}'`)
  }

  parseProgram(): Stmt[] {
    const stmts: Stmt[] = []
    while (!this.match('eof')) {
      stmts.push(this.parseStmt())
    }
    return stmts
  }

  private parseBlock(): Stmt[] {
    this.eat('punc', '{')
    const body: Stmt[] = []
    while (!this.match('punc', '}') && !this.match('eof')) {
      body.push(this.parseStmt())
    }
    this.eat('punc', '}')
    return body
  }

  private parseStmt(): Stmt {
    const t = this.peek()
    if (t.kind === 'punc' && t.value === ';') {
      this.next()
      return { type: 'Empty' }
    }
    if (t.kind === 'punc' && t.value === '{') {
      return { type: 'Block', body: this.parseBlock() }
    }
    if (t.kind === 'kw') {
      if (t.value === 'const' || t.value === 'let' || t.value === 'var') {
        const s = this.parseVarDecl()
        this.eatSemi()
        return s
      }
      if (t.value === 'function') return this.parseFuncDecl()
      if (t.value === 'return') return this.parseReturn()
      if (t.value === 'if') return this.parseIf()
      if (t.value === 'for') return this.parseFor()
      if (t.value === 'while') return this.parseWhile()
      if (t.value === 'do') return this.parseDoWhile()
      if (t.value === 'switch') return this.parseSwitch()
      if (t.value === 'break') {
        this.next()
        this.eatSemi()
        return { type: 'Break' }
      }
      if (t.value === 'continue') {
        this.next()
        this.eatSemi()
        return { type: 'Continue' }
      }
      if (t.value === 'try') return this.parseTry()
      if (t.value === 'throw') {
        this.next()
        if (this.peek().lineBefore) throw new SyntaxError('Illegal newline after throw')
        const arg = this.parseExpr()
        this.eatSemi()
        return { type: 'Throw', arg }
      }
    }
    const expr = this.parseExpr()
    this.eatSemi()
    return { type: 'ExprStmt', expr }
  }

  private parsePattern(): Pattern {
    const t = this.peek()
    if (t.kind === 'id') {
      this.next()
      return { type: 'IdPat', name: t.value }
    }
    if (t.kind === 'punc' && t.value === '[') {
      this.next()
      const elements: Array<Pattern | null> = []
      const defaults: Array<Expr | null> = []
      let rest: Pattern | null = null
      while (!this.match('punc', ']') && !this.match('eof')) {
        if (this.match('punc', ',')) {
          elements.push(null)
          defaults.push(null)
          this.next()
          continue
        }
        if (this.match('punc', '...')) {
          this.next()
          rest = this.parsePattern()
          if (this.match('punc', ',')) this.next()
          break
        }
        const pat = this.parsePattern()
        let def: Expr | null = null
        if (this.match('op', '=')) {
          this.next()
          def = this.parseAssign()
        }
        elements.push(pat)
        defaults.push(def)
        if (this.match('punc', ',')) this.next()
        else break
      }
      this.eat('punc', ']')
      return { type: 'ArrayPat', elements, rest, defaults }
    }
    if (t.kind === 'punc' && t.value === '{') {
      this.next()
      const props: Array<{ key: string; target: Pattern; defaultVal: Expr | null }> = []
      let rest: string | null = null
      while (!this.match('punc', '}') && !this.match('eof')) {
        if (this.match('punc', '...')) {
          this.next()
          rest = this.eat('id').value
          if (this.match('punc', ',')) this.next()
          break
        }
        const keyTok = this.next()
        if (keyTok.kind !== 'id' && keyTok.kind !== 'str' && keyTok.kind !== 'kw') {
          throw new SyntaxError(`Invalid object pattern key '${keyTok.value}'`)
        }
        const key = keyTok.value
        let target: Pattern = { type: 'IdPat', name: key }
        if (this.match('punc', ':')) {
          this.next()
          target = this.parsePattern()
        }
        let defaultVal: Expr | null = null
        if (this.match('op', '=')) {
          this.next()
          defaultVal = this.parseAssign()
        }
        props.push({ key, target, defaultVal })
        if (this.match('punc', ',')) this.next()
        else break
      }
      this.eat('punc', '}')
      return { type: 'ObjectPat', props, rest }
    }
    throw new SyntaxError(`Invalid destructuring pattern near '${t.value}'`)
  }

  private parseVarDecl(): Extract<Stmt, { type: 'VarDecl' }> {
    const kw = this.next().value as 'const' | 'let' | 'var'
    const decls: Array<{ pat: Pattern; init: Expr | null }> = []
    while (true) {
      const pat = this.parsePattern()
      let init: Expr | null = null
      if (this.match('op', '=')) {
        this.next()
        init = this.parseAssign()
      }
      decls.push({ pat, init })
      if (this.match('punc', ',')) this.next()
      else break
    }
    return { type: 'VarDecl', kind: kw, decls }
  }

  private parseParams(): ParamSpec[] {
    this.eat('punc', '(')
    const params: ParamSpec[] = []
    while (!this.match('punc', ')') && !this.match('eof')) {
      let rest = false
      if (this.match('punc', '...')) {
        this.next()
        rest = true
      }
      const pat = this.parsePattern()
      let defaultVal: Expr | null = null
      if (!rest && this.match('op', '=')) {
        this.next()
        defaultVal = this.parseAssign()
      }
      params.push({ pat, defaultVal, rest })
      if (this.match('punc', ',')) this.next()
      else break
    }
    this.eat('punc', ')')
    return params
  }

  private parseFuncDecl(): Stmt {
    this.eat('kw', 'function')
    const name = this.eat('id').value
    const params = this.parseParams()
    const body = this.parseBlock()
    return { type: 'FuncDecl', name, params, body }
  }

  private parseReturn(): Stmt {
    this.eat('kw', 'return')
    const nxt = this.peek()
    if (nxt.kind === 'eof' || nxt.value === ';' || nxt.value === '}' || nxt.lineBefore) {
      if (nxt.value === ';') this.next()
      return { type: 'Return', arg: null }
    }
    const arg = this.parseExpr()
    this.eatSemi()
    return { type: 'Return', arg }
  }

  private parseIf(): Stmt {
    this.eat('kw', 'if')
    this.eat('punc', '(')
    const test = this.parseExpr()
    this.eat('punc', ')')
    const cons = this.parseStmt()
    let alt: Stmt | null = null
    if (this.match('kw', 'else')) {
      this.next()
      alt = this.parseStmt()
    }
    return { type: 'If', test, cons, alt }
  }

  private parseFor(): Stmt {
    this.eat('kw', 'for')
    this.eat('punc', '(')
    if (this.match('punc', ';')) {
      this.next()
      const test = this.match('punc', ';') ? null : this.parseExpr()
      this.eat('punc', ';')
      const update = this.match('punc', ')') ? null : this.parseExpr()
      this.eat('punc', ')')
      return { type: 'For', init: null, test, update, body: this.parseStmt() }
    }
    if (this.match('kw', 'const') || this.match('kw', 'let') || this.match('kw', 'var')) {
      const kw = this.next().value as 'const' | 'let' | 'var'
      const firstPat = this.parsePattern()
      if (this.match('kw', 'of') || this.match('kw', 'in')) {
        const isIn = this.next().value === 'in'
        const iter = this.parseExpr()
        this.eat('punc', ')')
        return { type: 'ForOf', kind: kw, pat: firstPat, iter, body: this.parseStmt(), isIn }
      }
      const decls: Array<{ pat: Pattern; init: Expr | null }> = []
      let initExpr: Expr | null = null
      if (this.match('op', '=')) {
        this.next()
        initExpr = this.parseAssign()
      }
      decls.push({ pat: firstPat, init: initExpr })
      while (this.match('punc', ',')) {
        this.next()
        const pat = this.parsePattern()
        let v: Expr | null = null
        if (this.match('op', '=')) {
          this.next()
          v = this.parseAssign()
        }
        decls.push({ pat, init: v })
      }
      this.eat('punc', ';')
      const test = this.match('punc', ';') ? null : this.parseExpr()
      this.eat('punc', ';')
      const update = this.match('punc', ')') ? null : this.parseExpr()
      this.eat('punc', ')')
      return { type: 'For', init: { type: 'VarDecl', kind: kw, decls }, test, update, body: this.parseStmt() }
    }

    const init = this.parseExpr()
    this.eat('punc', ';')
    const test = this.match('punc', ';') ? null : this.parseExpr()
    this.eat('punc', ';')
    const update = this.match('punc', ')') ? null : this.parseExpr()
    this.eat('punc', ')')
    return { type: 'For', init, test, update, body: this.parseStmt() }
  }

  private parseWhile(): Stmt {
    this.eat('kw', 'while')
    this.eat('punc', '(')
    const test = this.parseExpr()
    this.eat('punc', ')')
    return { type: 'While', test, body: this.parseStmt() }
  }

  private parseDoWhile(): Stmt {
    this.eat('kw', 'do')
    const body = this.parseStmt()
    this.eat('kw', 'while')
    this.eat('punc', '(')
    const test = this.parseExpr()
    this.eat('punc', ')')
    this.eatSemi()
    return { type: 'DoWhile', body, test }
  }

  private parseSwitch(): Stmt {
    this.eat('kw', 'switch')
    this.eat('punc', '(')
    const disc = this.parseExpr()
    this.eat('punc', ')')
    this.eat('punc', '{')
    const cases: Array<{ test: Expr | null; body: Stmt[] }> = []
    while (!this.match('punc', '}') && !this.match('eof')) {
      let test: Expr | null = null
      if (this.match('kw', 'case')) {
        this.next()
        test = this.parseExpr()
        this.eat('punc', ':')
      } else if (this.match('kw', 'default')) {
        this.next()
        this.eat('punc', ':')
      } else {
        throw new SyntaxError(`Unexpected token '${this.peek().value}' in switch`)
      }
      const body: Stmt[] = []
      while (!this.match('kw', 'case') && !this.match('kw', 'default') && !this.match('punc', '}') && !this.match('eof')) {
        body.push(this.parseStmt())
      }
      cases.push({ test, body })
    }
    this.eat('punc', '}')
    return { type: 'Switch', disc, cases }
  }

  private parseTry(): Stmt {
    this.eat('kw', 'try')
    const block = this.parseBlock()
    let catchParam: Pattern | null = null
    let catchBlock: Stmt[] | null = null
    let finalBlock: Stmt[] | null = null
    if (this.match('kw', 'catch')) {
      this.next()
      if (this.match('punc', '(')) {
        this.next()
        catchParam = this.parsePattern()
        this.eat('punc', ')')
      }
      catchBlock = this.parseBlock()
    }
    if (this.match('kw', 'finally')) {
      this.next()
      finalBlock = this.parseBlock()
    }
    return { type: 'Try', block, catchParam, catchBlock, finalBlock }
  }

  private parseExpr(): Expr {
    const first = this.parseAssign()
    if (!this.match('punc', ',')) return first
    const exprs = [first]
    while (this.match('punc', ',')) {
      this.next()
      exprs.push(this.parseAssign())
    }
    return { type: 'Seq', exprs }
  }

  private tryParseArrow(): Expr | null {
    const saved = this.idx
    try {
      let params: ParamSpec[]
      if (this.match('id') && this.peek(1).kind === 'op' && this.peek(1).value === '=>') {
        const name = this.next().value
        params = [{ pat: { type: 'IdPat', name }, defaultVal: null, rest: false }]
      } else if (this.match('punc', '(')) {
        params = this.parseParams()
      } else {
        return null
      }
      if (!this.match('op', '=>')) {
        this.idx = saved
        return null
      }
      this.next()
      const body = this.match('punc', '{') ? this.parseBlock() : this.parseAssign()
      return { type: 'Arrow', params, body }
    } catch {
      this.idx = saved
      return null
    }
  }

  private parseAssign(): Expr {
    const arrow = this.tryParseArrow()
    if (arrow) return arrow
    const left = this.parseTernary()
    const t = this.peek()
    if (
      t.kind === 'op' &&
      (t.value === '=' || t.value === '+=' || t.value === '-=' || t.value === '*=' || t.value === '/=' ||
        t.value === '%=' || t.value === '**=' || t.value === '??=' || t.value === '||=' || t.value === '&&=')
    ) {
      this.next()
      const right = this.parseAssign()
      return { type: 'Assign', op: t.value, left, right }
    }
    return left
  }

  private parseTernary(): Expr {
    const test = this.parseNullish()
    if (!this.match('op', '?')) return test
    this.next()
    const cons = this.parseAssign()
    this.eat('punc', ':')
    const alt = this.parseAssign()
    return { type: 'Ternary', test, cons, alt }
  }

  private parseNullish(): Expr {
    let left = this.parseOr()
    while (this.match('op', '??')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseOr() }
    }
    return left
  }

  private parseOr(): Expr {
    let left = this.parseAnd()
    while (this.match('op', '||')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseAnd() }
    }
    return left
  }

  private parseAnd(): Expr {
    let left = this.parseBitOr()
    while (this.match('op', '&&')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseBitOr() }
    }
    return left
  }

  private parseBitOr(): Expr {
    let left = this.parseBitXor()
    while (this.match('op', '|')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseBitXor() }
    }
    return left
  }

  private parseBitXor(): Expr {
    let left = this.parseBitAnd()
    while (this.match('op', '^')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseBitAnd() }
    }
    return left
  }

  private parseBitAnd(): Expr {
    let left = this.parseEquality()
    while (this.match('op', '&')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseEquality() }
    }
    return left
  }

  private parseEquality(): Expr {
    let left = this.parseRelational()
    while (this.match('op', '===') || this.match('op', '!==') || this.match('op', '==') || this.match('op', '!=')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseRelational() }
    }
    return left
  }

  private parseRelational(): Expr {
    let left = this.parseShift()
    while (
      this.match('op', '<') || this.match('op', '<=') || this.match('op', '>') || this.match('op', '>=') ||
      this.match('kw', 'in')
    ) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseShift() }
    }
    return left
  }

  private parseShift(): Expr {
    let left = this.parseAdditive()
    while (this.match('op', '<<') || this.match('op', '>>') || this.match('op', '>>>')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseAdditive() }
    }
    return left
  }

  private parseAdditive(): Expr {
    let left = this.parseMult()
    while (this.match('op', '+') || this.match('op', '-')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parseMult() }
    }
    return left
  }

  private parseMult(): Expr {
    let left = this.parsePow()
    while (this.match('op', '*') || this.match('op', '/') || this.match('op', '%')) {
      const op = this.next().value
      left = { type: 'Bin', op, left, right: this.parsePow() }
    }
    return left
  }

  private parsePow(): Expr {
    const left = this.parseUnary()
    if (this.match('op', '**')) {
      const op = this.next().value
      return { type: 'Bin', op, left, right: this.parsePow() }
    }
    return left
  }

  private parseUnary(): Expr {
    const t = this.peek()
    if (t.kind === 'op' && (t.value === '++' || t.value === '--')) {
      this.next()
      return { type: 'Update', op: t.value, arg: this.parseUnary(), prefix: true }
    }
    if (
      (t.kind === 'op' && (t.value === '+' || t.value === '-' || t.value === '!' || t.value === '~')) ||
      (t.kind === 'kw' && (t.value === 'typeof' || t.value === 'void'))
    ) {
      this.next()
      return { type: 'Unary', op: t.value, arg: this.parseUnary() }
    }
    return this.parsePostfix()
  }

  private parsePostfix(): Expr {
    const expr = this.parseCallMember(true)
    const t = this.peek()
    if (!t.lineBefore && t.kind === 'op' && (t.value === '++' || t.value === '--')) {
      this.next()
      return { type: 'Update', op: t.value, arg: expr, prefix: false }
    }
    return expr
  }

  private parseArgs(): Array<{ expr: Expr; spread: boolean }> {
    this.eat('punc', '(')
    const args: Array<{ expr: Expr; spread: boolean }> = []
    while (!this.match('punc', ')') && !this.match('eof')) {
      const spread = this.match('punc', '...')
      if (spread) this.next()
      args.push({ expr: this.parseAssign(), spread })
      if (this.match('punc', ',')) this.next()
      else break
    }
    this.eat('punc', ')')
    return args
  }

  private parseCallMember(allowCall: boolean): Expr {
    let expr: Expr
    if (this.match('kw', 'new')) {
      this.next()
      const callee = this.parseCallMember(false)
      const args = this.match('punc', '(') ? this.parseArgs() : []
      expr = { type: 'New', callee, args }
    } else {
      expr = this.parsePrimary()
    }

    while (true) {
      if (this.match('punc', '?.')) {
        this.next()
        if (allowCall && this.match('punc', '(')) {
          expr = { type: 'Call', callee: expr, args: this.parseArgs(), optional: true }
        } else if (this.match('punc', '[')) {
          this.next()
          const prop = this.parseExpr()
          this.eat('punc', ']')
          expr = { type: 'Member', obj: expr, prop, computed: true, optional: true }
        } else {
          const propTok = this.next()
          if (propTok.kind !== 'id' && propTok.kind !== 'kw') throw new SyntaxError(`Invalid property '${propTok.value}'`)
          expr = { type: 'Member', obj: expr, prop: propTok.value, computed: false, optional: true }
        }
      } else if (this.match('punc', '.')) {
        this.next()
        const propTok = this.next()
        if (propTok.kind !== 'id' && propTok.kind !== 'kw') throw new SyntaxError(`Invalid property '${propTok.value}'`)
        expr = { type: 'Member', obj: expr, prop: propTok.value, computed: false, optional: false }
      } else if (this.match('punc', '[')) {
        this.next()
        const prop = this.parseExpr()
        this.eat('punc', ']')
        expr = { type: 'Member', obj: expr, prop, computed: true, optional: false }
      } else if (allowCall && this.match('punc', '(')) {
        expr = { type: 'Call', callee: expr, args: this.parseArgs(), optional: false }
      } else {
        break
      }
    }
    return expr
  }

  private parsePrimary(): Expr {
    const t = this.peek()
    if (t.kind === 'num') {
      this.next()
      return { type: 'Lit', value: t.numValue }
    }
    if (t.kind === 'str') {
      this.next()
      return { type: 'Lit', value: t.value }
    }
    if (t.kind === 'lit') {
      this.next()
      return { type: 'Lit', value: t.litValue }
    }
    if (t.kind === 'tmpl') {
      this.next()
      const parts = (t.tmplParts || []).map((p) => {
        if (!p.isExpr) return { str: p.raw }
        const subParser = new Parser(tokenize(p.raw))
        return { expr: subParser.parseExpr() }
      })
      return { type: 'Template', parts }
    }
    if (t.kind === 'kw') {
      if (t.value === 'true') {
        this.next()
        return { type: 'Lit', value: true }
      }
      if (t.value === 'false') {
        this.next()
        return { type: 'Lit', value: false }
      }
      if (t.value === 'null') {
        this.next()
        return { type: 'Lit', value: null }
      }
      if (t.value === 'function') {
        this.next()
        const name = this.match('id') ? this.next().value : null
        const params = this.parseParams()
        const body = this.parseBlock()
        return { type: 'FuncExpr', name, params, body }
      }
    }
    if (t.kind === 'id') {
      this.next()
      return { type: 'Id', name: t.value }
    }
    if (t.kind === 'punc' && t.value === '(') {
      this.next()
      const expr = this.parseExpr()
      this.eat('punc', ')')
      return expr
    }
    if (t.kind === 'punc' && t.value === '[') {
      this.next()
      const items: Array<{ expr: Expr; spread: boolean } | null> = []
      while (!this.match('punc', ']') && !this.match('eof')) {
        if (this.match('punc', ',')) {
          items.push(null)
          this.next()
          continue
        }
        const spread = this.match('punc', '...')
        if (spread) this.next()
        items.push({ expr: this.parseAssign(), spread })
        if (this.match('punc', ',')) this.next()
        else break
      }
      this.eat('punc', ']')
      return { type: 'ArrayLit', items }
    }
    if (t.kind === 'punc' && t.value === '{') {
      this.next()
      const props: Array<{ key?: Expr; keyName?: string; computed?: boolean; value: Expr; spread?: boolean }> = []
      while (!this.match('punc', '}') && !this.match('eof')) {
        if (this.match('punc', '...')) {
          this.next()
          props.push({ spread: true, value: this.parseAssign() })
        } else if (this.match('punc', '[')) {
          this.next()
          const keyExpr = this.parseExpr()
          this.eat('punc', ']')
          if (this.match('punc', '(')) {
            const params = this.parseParams()
            const body = this.parseBlock()
            props.push({ key: keyExpr, computed: true, value: { type: 'FuncExpr', name: null, params, body } })
          } else {
            this.eat('punc', ':')
            props.push({ key: keyExpr, computed: true, value: this.parseAssign() })
          }
        } else {
          const keyTok = this.next()
          if (keyTok.kind !== 'id' && keyTok.kind !== 'str' && keyTok.kind !== 'num' && keyTok.kind !== 'kw') {
            throw new SyntaxError(`Invalid object key '${keyTok.value}'`)
          }
          const keyName = keyTok.value
          if (this.match('punc', '(')) {
            const params = this.parseParams()
            const body = this.parseBlock()
            props.push({ keyName, value: { type: 'FuncExpr', name: null, params, body } })
          } else if (this.match('punc', ':')) {
            this.next()
            props.push({ keyName, value: this.parseAssign() })
          } else if (keyTok.kind === 'id') {
            props.push({ keyName, value: { type: 'Id', name: keyName } })
          } else {
            throw new SyntaxError(`Expected ':' after '${keyName}'`)
          }
        }
        if (this.match('punc', ',')) this.next()
        else break
      }
      this.eat('punc', '}')
      return { type: 'ObjectLit', props }
    }
    throw new SyntaxError(`Unexpected token '${t.value || 'EOF'}'`)
  }
}

// ------------------------------------------------------------------ Scope & Evaluator

interface Slot {
  value: unknown
  isConst: boolean
}

class Env {
  private vars = new Map<string, Slot>()
  constructor(private parent: Env | null = null) {}

  define(name: string, value: unknown, isConst: boolean): void {
    this.vars.set(name, { value, isConst })
  }

  hasOwn(name: string): boolean {
    return this.vars.has(name)
  }

  get(name: string): unknown {
    let cur: Env | null = this
    while (cur) {
      const slot = cur.vars.get(name)
      if (slot) return slot.value
      cur = cur.parent
    }
    throw new ReferenceError(`${name} is not defined`)
  }

  set(name: string, value: unknown): void {
    let cur: Env | null = this
    while (cur) {
      const slot = cur.vars.get(name)
      if (slot) {
        if (slot.isConst) throw new TypeError(`Assignment to constant variable '${name}'`)
        slot.value = value
        return
      }
      cur = cur.parent
    }
    throw new ReferenceError(`${name} is not defined`)
  }
}

const SIGNAL_RETURN = Symbol('return')
const SIGNAL_BREAK = Symbol('break')
const SIGNAL_CONTINUE = Symbol('continue')

interface ControlSignal {
  kind: typeof SIGNAL_RETURN | typeof SIGNAL_BREAK | typeof SIGNAL_CONTINUE
  value?: unknown
}

function isSignal(v: unknown): v is ControlSignal {
  return Boolean(v && typeof v === 'object' && 'kind' in (v as Record<string, unknown>))
}

function assertPropAllowed(prop: string): void {
  if (FORBIDDEN_PROPS.has(prop)) {
    throw new Error(`Access to '${prop}' is blocked in sandbox`)
  }
}

export function runSandboxedJS(
  source: string,
  globals: Record<string, unknown>,
  options?: { maxSteps?: number; maxTickSteps?: number },
): void {
  const tokens = tokenize(source)
  const stmts = new Parser(tokens).parseProgram()

  const rootEnv = new Env(null)
  for (const [k, v] of Object.entries(globals)) {
    rootEnv.define(k, v, true)
  }

  const maxSteps = options?.maxSteps ?? 200000
  const maxTickSteps = options?.maxTickSteps ?? 25000

  let budget = { steps: 0, limit: maxSteps }
  let activeExecDepth = 0
  const step = () => {
    if (++budget.steps > budget.limit) {
      throw new Error('figure3d script exceeded execution step limit')
    }
  }

  const bindPattern = (pat: Pattern, val: unknown, env: Env, isConst: boolean, defineMode: boolean): void => {
    if (pat.type === 'IdPat') {
      if (defineMode) env.define(pat.name, val, isConst)
      else env.set(pat.name, val)
      return
    }
    if (pat.type === 'ArrayPat') {
      const arr = Array.from((val as Iterable<unknown>) || [])
      pat.elements.forEach((sub, idx) => {
        if (!sub) return
        let item = arr[idx]
        if (item === undefined && pat.defaults[idx]) item = evalExpr(pat.defaults[idx]!, env)
        bindPattern(sub, item, env, isConst, defineMode)
      })
      if (pat.rest) {
        bindPattern(pat.rest, arr.slice(pat.elements.length), env, isConst, defineMode)
      }
      return
    }
    if (pat.type === 'ObjectPat') {
      if (val == null) throw new TypeError('Cannot destructure undefined or null')
      const obj = val as Record<string, unknown>
      const used = new Set<string>()
      for (const p of pat.props) {
        assertPropAllowed(p.key)
        used.add(p.key)
        let propVal = obj[p.key]
        if (propVal === undefined && p.defaultVal) propVal = evalExpr(p.defaultVal, env)
        bindPattern(p.target, propVal, env, isConst, defineMode)
      }
      if (pat.rest) {
        const restObj: Record<string, unknown> = {}
        for (const k of Object.keys(obj)) {
          if (!used.has(k) && !FORBIDDEN_PROPS.has(k)) restObj[k] = obj[k]
        }
        if (defineMode) env.define(pat.rest, restObj, isConst)
        else env.set(pat.rest, restObj)
      }
    }
  }

  const makeCallable = (params: ParamSpec[], body: Expr | Stmt[], closureEnv: Env, fnName: string | null) => {
    const fn = function (...args: unknown[]) {
      const prevBudget = budget
      const isNestedCall = activeExecDepth > 0
      if (!isNestedCall) {
        budget = { steps: 0, limit: maxTickSteps }
      }
      activeExecDepth++
      try {
        const callEnv = new Env(closureEnv)
        if (fnName) callEnv.define(fnName, fn, true)
        params.forEach((p, idx) => {
          if (p.rest) {
            bindPattern(p.pat, args.slice(idx), callEnv, false, true)
          } else {
            let v = args[idx]
            if (v === undefined && p.defaultVal) v = evalExpr(p.defaultVal, callEnv)
            bindPattern(p.pat, v, callEnv, false, true)
          }
        })
        if (!Array.isArray(body)) {
          return evalExpr(body, callEnv)
        }
        hoistFunctions(body, callEnv)
        const sig = execStmts(body, callEnv)
        if (sig && sig.kind === SIGNAL_RETURN) return sig.value
        return undefined
      } finally {
        activeExecDepth--
        budget = prevBudget
      }
    }
    return fn
  }

  const hoistFunctions = (stmts: Stmt[], env: Env): void => {
    for (const s of stmts) {
      if (s.type === 'FuncDecl') {
        env.define(s.name, makeCallable(s.params, s.body, env, s.name), false)
      }
    }
  }

  const evalMember = (expr: Extract<Expr, { type: 'Member' }>, env: Env): { obj: unknown; prop: string } => {
    const obj = evalExpr(expr.obj, env)
    const rawProp = expr.computed ? evalExpr(expr.prop as Expr, env) : (expr.prop as string)
    const prop = String(rawProp)
    assertPropAllowed(prop)
    return { obj, prop }
  }

  const applyAssignOp = (op: string, cur: unknown, rhs: unknown): unknown => {
    switch (op) {
      case '=': return rhs
      case '+=': return (cur as number) + (rhs as number)
      case '-=': return (cur as number) - (rhs as number)
      case '*=': return (cur as number) * (rhs as number)
      case '/=': return (cur as number) / (rhs as number)
      case '%=': return (cur as number) % (rhs as number)
      case '**=': return (cur as number) ** (rhs as number)
      case '??=': return cur ?? rhs
      case '||=': return cur || rhs
      case '&&=': return cur && rhs
      default: return rhs
    }
  }

  const evalExpr = (expr: Expr, env: Env): unknown => {
    step()
    switch (expr.type) {
      case 'Lit':
        return expr.value
      case 'Id':
        return env.get(expr.name)
      case 'Template':
        return expr.parts.map((p) => (p.expr ? String(evalExpr(p.expr, env)) : p.str ?? '')).join('')
      case 'ArrayLit': {
        const out: unknown[] = []
        for (const item of expr.items) {
          if (!item) {
            out.push(undefined)
          } else if (item.spread) {
            const iter = evalExpr(item.expr, env) as Iterable<unknown>
            out.push(...iter)
          } else {
            out.push(evalExpr(item.expr, env))
          }
        }
        return out
      }
      case 'ObjectLit': {
        const out: Record<string, unknown> = {}
        for (const p of expr.props) {
          if (p.spread) {
            const src = evalExpr(p.value, env)
            if (src && typeof src === 'object') {
              for (const k of Object.keys(src as Record<string, unknown>)) {
                if (!FORBIDDEN_PROPS.has(k)) out[k] = (src as Record<string, unknown>)[k]
              }
            }
          } else {
            const k = p.computed ? String(evalExpr(p.key!, env)) : p.keyName!
            assertPropAllowed(k)
            out[k] = evalExpr(p.value, env)
          }
        }
        return out
      }
      case 'Arrow':
        return makeCallable(expr.params, expr.body, env, null)
      case 'FuncExpr':
        return makeCallable(expr.params, expr.body, env, expr.name)
      case 'Seq': {
        let last: unknown
        for (const e of expr.exprs) last = evalExpr(e, env)
        return last
      }
      case 'Ternary':
        return evalExpr(expr.test, env) ? evalExpr(expr.cons, env) : evalExpr(expr.alt, env)
      case 'Unary': {
        const v = evalExpr(expr.arg, env)
        switch (expr.op) {
          case '+': return +(v as number)
          case '-': return -(v as number)
          case '!': return !v
          case '~': return ~(v as number)
          case 'typeof': return typeof v
          case 'void': return undefined
          default: return v
        }
      }
      case 'Update': {
        const delta = expr.op === '++' ? 1 : -1
        if (expr.arg.type === 'Id') {
          const oldVal = Number(env.get(expr.arg.name))
          const nextVal = oldVal + delta
          env.set(expr.arg.name, nextVal)
          return expr.prefix ? nextVal : oldVal
        }
        if (expr.arg.type === 'Member') {
          const { obj, prop } = evalMember(expr.arg, env)
          if (obj == null) throw new TypeError(`Cannot update property '${prop}' of ${String(obj)}`)
          const rec = obj as Record<string, unknown>
          const oldVal = Number(rec[prop])
          const nextVal = oldVal + delta
          rec[prop] = nextVal
          return expr.prefix ? nextVal : oldVal
        }
        throw new SyntaxError('Invalid left-hand side in update expression')
      }
      case 'Assign': {
        if (expr.left.type === 'Id') {
          const nextVal =
            expr.op === '='
              ? evalExpr(expr.right, env)
              : applyAssignOp(expr.op, env.get(expr.left.name), evalExpr(expr.right, env))
          env.set(expr.left.name, nextVal)
          return nextVal
        }
        if (expr.left.type === 'Member') {
          const { obj, prop } = evalMember(expr.left, env)
          if (obj == null) throw new TypeError(`Cannot set properties of ${String(obj)} (setting '${prop}')`)
          const rec = obj as Record<string, unknown>
          const nextVal =
            expr.op === '=' ? evalExpr(expr.right, env) : applyAssignOp(expr.op, rec[prop], evalExpr(expr.right, env))
          rec[prop] = nextVal
          return nextVal
        }
        throw new SyntaxError('Invalid left-hand side in assignment')
      }
      case 'Bin': {
        if (expr.op === '&&') {
          const l = evalExpr(expr.left, env)
          return l ? evalExpr(expr.right, env) : l
        }
        if (expr.op === '||') {
          const l = evalExpr(expr.left, env)
          return l ? l : evalExpr(expr.right, env)
        }
        if (expr.op === '??') {
          const l = evalExpr(expr.left, env)
          return l !== null && l !== undefined ? l : evalExpr(expr.right, env)
        }
        const l = evalExpr(expr.left, env)
        const r = evalExpr(expr.right, env)
        switch (expr.op) {
          case '+': return (l as number) + (r as number)
          case '-': return (l as number) - (r as number)
          case '*': return (l as number) * (r as number)
          case '/': return (l as number) / (r as number)
          case '%': return (l as number) % (r as number)
          case '**': return (l as number) ** (r as number)
          case '==': return l == r
          case '!=': return l != r
          case '===': return l === r
          case '!==': return l !== r
          case '<': return (l as number) < (r as number)
          case '<=': return (l as number) <= (r as number)
          case '>': return (l as number) > (r as number)
          case '>=': return (l as number) >= (r as number)
          case '<<': return (l as number) << (r as number)
          case '>>': return (l as number) >> (r as number)
          case '>>>': return (l as number) >>> (r as number)
          case '&': return (l as number) & (r as number)
          case '|': return (l as number) | (r as number)
          case '^': return (l as number) ^ (r as number)
          case 'in': {
            const key = String(l)
            assertPropAllowed(key)
            return r != null && typeof r === 'object' && key in (r as object)
          }
          default: return undefined
        }
      }
      case 'Member': {
        const { obj, prop } = evalMember(expr, env)
        if (obj == null) {
          if (expr.optional) return undefined
          throw new TypeError(`Cannot read properties of ${String(obj)} (reading '${prop}')`)
        }
        return (obj as Record<string, unknown>)[prop]
      }
      case 'Call': {
        const args: unknown[] = []
        let thisArg: unknown = undefined
        let fn: unknown
        if (expr.callee.type === 'Member') {
          const { obj, prop } = evalMember(expr.callee, env)
          if (obj == null) {
            if (expr.callee.optional || expr.optional) return undefined
            throw new TypeError(`Cannot read properties of ${String(obj)} (reading '${prop}')`)
          }
          thisArg = obj
          fn = (obj as Record<string, unknown>)[prop]
        } else {
          fn = evalExpr(expr.callee, env)
        }
        for (const a of expr.args) {
          if (a.spread) args.push(...(evalExpr(a.expr, env) as Iterable<unknown>))
          else args.push(evalExpr(a.expr, env))
        }
        if (fn == null && expr.optional) return undefined
        if (typeof fn !== 'function') throw new TypeError(`${String(fn)} is not a function`)
        return (fn as (...x: unknown[]) => unknown).apply(thisArg, args)
      }
      case 'New': {
        const ctor = evalExpr(expr.callee, env)
        if (!SAFE_CONSTRUCTORS.has(ctor)) {
          throw new Error('Constructor is not allowed in figure3d sandbox')
        }
        const args: unknown[] = []
        for (const a of expr.args) {
          if (a.spread) args.push(...(evalExpr(a.expr, env) as Iterable<unknown>))
          else args.push(evalExpr(a.expr, env))
        }
        return new (ctor as new (...x: unknown[]) => unknown)(...args)
      }
    }
  }

  const execStmt = (stmt: Stmt, env: Env): ControlSignal | undefined => {
    step()
    switch (stmt.type) {
      case 'Empty':
      case 'FuncDecl':
        return undefined
      case 'Block': {
        const blockEnv = new Env(env)
        hoistFunctions(stmt.body, blockEnv)
        return execStmts(stmt.body, blockEnv)
      }
      case 'VarDecl': {
        for (const d of stmt.decls) {
          const v = d.init ? evalExpr(d.init, env) : undefined
          bindPattern(d.pat, v, env, stmt.kind === 'const', true)
        }
        return undefined
      }
      case 'Return':
        return { kind: SIGNAL_RETURN, value: stmt.arg ? evalExpr(stmt.arg, env) : undefined }
      case 'Break':
        return { kind: SIGNAL_BREAK }
      case 'Continue':
        return { kind: SIGNAL_CONTINUE }
      case 'Throw':
        throw evalExpr(stmt.arg, env)
      case 'ExprStmt':
        evalExpr(stmt.expr, env)
        return undefined
      case 'If': {
        if (evalExpr(stmt.test, env)) return execStmt(stmt.cons, env)
        if (stmt.alt) return execStmt(stmt.alt, env)
        return undefined
      }
      case 'While': {
        while (evalExpr(stmt.test, env)) {
          const sig = execStmt(stmt.body, env)
          if (sig) {
            if (sig.kind === SIGNAL_BREAK) break
            if (sig.kind === SIGNAL_RETURN) return sig
          }
        }
        return undefined
      }
      case 'DoWhile': {
        do {
          const sig = execStmt(stmt.body, env)
          if (sig) {
            if (sig.kind === SIGNAL_BREAK) break
            if (sig.kind === SIGNAL_RETURN) return sig
          }
        } while (evalExpr(stmt.test, env))
        return undefined
      }
      case 'For': {
        const forEnv = new Env(env)
        const loopLetNames: string[] = []
        if (stmt.init) {
          if ('type' in stmt.init && (stmt.init.type === 'VarDecl' || stmt.init.type === 'Empty')) {
            execStmt(stmt.init as Stmt, forEnv)
            if (stmt.init.type === 'VarDecl' && stmt.init.kind === 'let') {
              for (const d of stmt.init.decls) {
                if (d.pat.type === 'IdPat') loopLetNames.push(d.pat.name)
              }
            }
          } else {
            evalExpr(stmt.init as Expr, forEnv)
          }
        }
        while (!stmt.test || evalExpr(stmt.test, forEnv)) {
          let bodyEnv = forEnv
          if (loopLetNames.length > 0) {
            bodyEnv = new Env(forEnv)
            for (const name of loopLetNames) {
              bodyEnv.define(name, forEnv.get(name), false)
            }
          }
          const sig = execStmt(stmt.body, bodyEnv)
          if (sig) {
            if (sig.kind === SIGNAL_BREAK) break
            if (sig.kind === SIGNAL_RETURN) return sig
          }
          if (stmt.update) evalExpr(stmt.update, forEnv)
        }
        return undefined
      }
      case 'ForOf': {
        const raw = evalExpr(stmt.iter, env)
        const items = stmt.isIn
          ? raw && typeof raw === 'object'
            ? Object.keys(raw as Record<string, unknown>).filter((k) => !FORBIDDEN_PROPS.has(k))
            : []
          : (raw as Iterable<unknown>)
        for (const item of items) {
          const iterEnv = new Env(env)
          if (stmt.kind) bindPattern(stmt.pat, item, iterEnv, stmt.kind === 'const', true)
          else bindPattern(stmt.pat, item, iterEnv, false, false)
          const sig = execStmt(stmt.body, iterEnv)
          if (sig) {
            if (sig.kind === SIGNAL_BREAK) break
            if (sig.kind === SIGNAL_RETURN) return sig
          }
        }
        return undefined
      }
      case 'Switch': {
        const disc = evalExpr(stmt.disc, env)
        const swEnv = new Env(env)
        let matched = false
        let defIdx = -1
        for (let i = 0; i < stmt.cases.length; i++) {
          const c = stmt.cases[i]
          if (c.test === null) {
            defIdx = i
            continue
          }
          if (matched || evalExpr(c.test, swEnv) === disc) {
            matched = true
            const sig = execStmts(c.body, swEnv)
            if (sig) {
              if (sig.kind === SIGNAL_BREAK) return undefined
              return sig
            }
          }
        }
        if (!matched && defIdx >= 0) {
          for (let i = defIdx; i < stmt.cases.length; i++) {
            const sig = execStmts(stmt.cases[i].body, swEnv)
            if (sig) {
              if (sig.kind === SIGNAL_BREAK) return undefined
              return sig
            }
          }
        }
        return undefined
      }
      case 'Try': {
        let outSig: ControlSignal | undefined
        try {
          const tryEnv = new Env(env)
          hoistFunctions(stmt.block, tryEnv)
          outSig = execStmts(stmt.block, tryEnv)
        } catch (err) {
          if (stmt.catchBlock) {
            const catchEnv = new Env(env)
            if (stmt.catchParam) bindPattern(stmt.catchParam, err, catchEnv, false, true)
            hoistFunctions(stmt.catchBlock, catchEnv)
            outSig = execStmts(stmt.catchBlock, catchEnv)
          } else {
            throw err
          }
        } finally {
          if (stmt.finalBlock) {
            const finEnv = new Env(env)
            hoistFunctions(stmt.finalBlock, finEnv)
            const finSig = execStmts(stmt.finalBlock, finEnv)
            if (finSig) outSig = finSig
          }
        }
        return outSig
      }
    }
  }

  const execStmts = (list: Stmt[], env: Env): ControlSignal | undefined => {
    for (const s of list) {
      const sig = execStmt(s, env)
      if (isSignal(sig)) return sig
    }
    return undefined
  }

  const userEnv = new Env(rootEnv)
  activeExecDepth++
  try {
    hoistFunctions(stmts, userEnv)
    execStmts(stmts, userEnv)
  } finally {
    activeExecDepth--
  }
}
