import js from '@eslint/js'
import reactHooks from 'eslint-plugin-react-hooks'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  { ignores: ['node_modules', 'out', 'dist', '.venv', 'models', 'data', 'vendor'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  // The rules that read the types: promises nobody waits for, conditions that cannot be false, cases left out.
  ...tseslint.configs.strictTypeCheckedOnly.map((config) => ({ ...config, files: ['src/**/*.{ts,tsx}'] })),
  {
    files: ['src/**/*.{ts,tsx}'],
    languageOptions: {
      parserOptions: { project: ['./tsconfig.web.json', './tsconfig.node.json'], tsconfigRootDir: import.meta.dirname }
    },
    linterOptions: { reportUnusedDisableDirectives: 'error' },
    rules: {
      // A new kind of message or state must be thought of everywhere the kinds are told apart.
      '@typescript-eslint/switch-exhaustiveness-check': ['error', { considerDefaultExhaustiveForUnions: false }],
      '@typescript-eslint/no-non-null-assertion': 'error',
      // "Step 2 of undefined": what may be missing is said some other way.
      '@typescript-eslint/restrict-template-expressions': ['error', { allowNumber: true, allowNullish: false }],
      // Style only.
      '@typescript-eslint/no-confusing-void-expression': 'off'
    }
  },
  {
    // A test that finds nothing where it looks should fail there.
    files: ['src/**/*.test.{ts,tsx}'],
    rules: { '@typescript-eslint/no-non-null-assertion': 'off' }
  },
  {
    files: ['src/renderer/**/*.{ts,tsx}'],
    plugins: { 'react-hooks': reactHooks },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'error',
      // What an effect returns is called when it ends: scrollIntoView returns a promise, and the window went blank.
      'no-restricted-syntax': [
        'error',
        {
          selector: "CallExpression[callee.name='useEffect'] > ArrowFunctionExpression[body.type!='BlockStatement']",
          message: 'Write the effect in braces: what it returns is run as its clean-up.'
        },
        {
          // The callsign's field took ten characters: "Cirrus 4 Golf Romeo" could not be typed.
          selector: "JSXAttribute[name.name='maxLength'] Literal[value<40]",
          message: 'Too short a field for what people write: 40 characters or more. The engine shortens what it must.'
        }
      ]
    }
  },
  {
    // Build and maintenance scripts run in Node.
    files: ['scripts/**/*.mjs', '*.mjs'],
    languageOptions: {
      globals: {
        console: 'readonly',
        process: 'readonly',
        Buffer: 'readonly',
        fetch: 'readonly',
        URL: 'readonly',
        setTimeout: 'readonly',
        clearTimeout: 'readonly'
      }
    },
    rules: {
      'no-restricted-globals': [
        'error',
        { name: 'fetch', message: 'Use download() of scripts/download.mjs: it asks again.' }
      ]
    }
  },
  {
    // Run inside the page.
    files: ['scripts/look-page.mjs'],
    languageOptions: { globals: { document: 'readonly', window: 'readonly', getComputedStyle: 'readonly' } }
  },
  { files: ['scripts/download.mjs'], rules: { 'no-restricted-globals': 'off' } }
)
