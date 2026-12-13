import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { BarWindow } from './BarWindow'
import '@fontsource-variable/nunito'
import './styles.css'

// The app opens this page in two windows: the full one, and the radio bar (main/views.ts).
const bar = new URLSearchParams(window.location.search).get('view') === 'bar'

createRoot(document.getElementById('root')!).render(<StrictMode>{bar ? <BarWindow /> : <App />}</StrictMode>)
