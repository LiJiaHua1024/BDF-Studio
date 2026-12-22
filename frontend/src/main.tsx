import ReactDOM from 'react-dom/client'
import App from './App'
import SubWindowApp from './components/SubWindowApp'
import { DawDialogHost, DawTooltipHost } from './components/daw'
import { isCopyableContextMenuTarget } from './clipboard'
import { isDesktopWebView, parseSubWindowParams } from './desktopBridge'
import { I18nProvider } from './i18n'
import './styles/tokens.css'
import './styles.css'
import './styles/primitives.css'
import './styles/transport.css'
import './styles/desktop-chrome.css'
import './styles/tracks-mixer-lanes.css'
import './styles/editors.css'
import './styles/inspector-modals.css'
import './styles/v2-studio.css'

if (typeof document !== 'undefined' && isDesktopWebView()) {
  document.addEventListener('contextmenu', event => {
    if (event.defaultPrevented) return
    const target = event.target as Element | null
    if (isCopyableContextMenuTarget(target)) return
    event.preventDefault()
  })
}

const subWindow = parseSubWindowParams(window.location.search)

ReactDOM.createRoot(document.getElementById('root')!).render(
  <I18nProvider>
    {subWindow.kind ? <SubWindowApp kind={subWindow.kind} initialProjectId={subWindow.projectId} /> : <App />}
    <DawDialogHost />
    <DawTooltipHost />
  </I18nProvider>,
)
