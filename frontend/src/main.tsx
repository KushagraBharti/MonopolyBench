import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { resolvePage } from '@/App'

const root = createRoot(document.getElementById('root')!)
resolvePage().then(
  page => root.render(<StrictMode>{page}</StrictMode>),
  error => {
    console.error(error)
    root.render(<main className="p-6" role="alert">
      <p>Couldn’t load this page. Check the connection or reload for the latest version.</p>
      <button className="brutal-btn mt-3" onClick={() => window.location.reload()}>Reload page</button>
    </main>)
  },
)
