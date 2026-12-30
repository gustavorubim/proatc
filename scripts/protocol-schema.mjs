// Writes tests/protocol.json: what src/shared/protocol.ts says of the messages between the engine and the window, in
// a form the engine's tests can read (tests/contract.py holds every message to it). CI checks that it is up to date:
//   node scripts/protocol-schema.mjs           write it
//   node scripts/protocol-schema.mjs --check   fail if it is not what protocol.ts says
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { format } from 'prettier'
import ts from 'typescript'

const SOURCE = fileURLToPath(new URL('../src/shared/protocol.ts', import.meta.url))
const TARGET = fileURLToPath(new URL('../tests/protocol.json', import.meta.url))

const program = ts.createProgram([SOURCE], { strict: true, target: ts.ScriptTarget.ES2022, noEmit: true })
const checker = program.getTypeChecker()
const source = program.getSourceFile(SOURCE)

/** @param {ts.Type} type */
function shape(type) {
  if (type.isUnion()) return { any: type.types.map(shape) }
  if (type.isIntersection()) return object(type)
  if (type.isStringLiteral() || type.isNumberLiteral()) return { is: type.value }
  if (type.flags & ts.TypeFlags.BooleanLiteral) return { is: checker.typeToString(type) === 'true' }
  if (type.flags & ts.TypeFlags.String) return 'string'
  if (type.flags & ts.TypeFlags.Number) return 'number'
  if (type.flags & ts.TypeFlags.Null) return 'null'
  if (type.flags & ts.TypeFlags.Undefined) return 'missing'
  if (type.flags & (ts.TypeFlags.Unknown | ts.TypeFlags.Any)) return 'anything'
  if (checker.isTupleType(type)) {
    const least = type.target.minLength
    const each = checker.getTypeArguments(type)
    const tuple = each.map((one, index) => shape(index < least ? one : checker.getNonNullableType(one)))
    return least < each.length ? { tuple, least } : { tuple } // the last ones may be left out
  }
  if (checker.isArrayType(type)) return { list: shape(checker.getTypeArguments(type)[0]) }
  if (type.flags & ts.TypeFlags.Object) return object(type)
  throw new Error(`protocol.ts uses a type this script does not know: ${checker.typeToString(type)}`)
}

function object(type) {
  const every = checker.getIndexInfoOfType(type, ts.IndexKind.String)
  const properties = checker.getPropertiesOfType(type)
  if (every && !properties.length) return { record: shape(every.type) }
  const fields = {}
  for (const property of properties) {
    const optional = Boolean(property.flags & ts.SymbolFlags.Optional)
    const of = checker.getTypeOfSymbolAtLocation(property, source)
    fields[optional ? `${property.name}?` : property.name] = shape(optional ? checker.getNonNullableType(of) : of)
    // `x?: T | null` may be null as well as left out.
    if (optional && of.isUnion() && of.types.some((one) => one.flags & ts.TypeFlags.Null)) {
      fields[`${property.name}?`] = { any: ['null', fields[`${property.name}?`]] }
    }
  }
  return { fields }
}

/** The members of a union of messages, by the field that names them. */
function byName(alias, key) {
  const symbol = checker.getExportsOfModule(checker.getSymbolAtLocation(source)).find((one) => one.name === alias)
  const type = checker.getDeclaredTypeOfSymbol(symbol)
  const named = {}
  for (const member of type.isUnion() ? type.types : [type]) {
    const name = checker.getTypeOfSymbolAtLocation(member.getProperty(key), source)
    for (const one of name.isUnion() ? name.types : [name]) named[one.value] = shape(member)
  }
  return named
}

const written = await format(
  JSON.stringify({ messages: byName('EngineMessage', 'type'), commands: byName('Command', 'cmd') }),
  { parser: 'json', printWidth: 120 }
)
if (!process.argv.includes('--check')) {
  writeFileSync(TARGET, written)
} else if (!existsSync(TARGET) || readFileSync(TARGET, 'utf8').replaceAll('\r\n', '\n') !== written) {
  console.error('tests/protocol.json is not what src/shared/protocol.ts says. Run: node scripts/protocol-schema.mjs')
  process.exit(1)
}
