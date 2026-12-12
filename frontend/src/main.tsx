import ReactDOM from 'react-dom/client'
import App from './App'
import SubWindowApp from './components/SubWindowApp'
import { parseSubWindowParams } from './desktopBridge'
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

const subWindow = parseSubWindowParams(window.location.search)

ReactDOM.createRoot(document.getElementById('root')!).render(
  <I18nProvider>
    {subWindow.kind ? <SubWindowApp kind={subWindow.kind} initialProjectId={subWindow.projectId} /> : <App />}
  </I18nProvider>,
)
