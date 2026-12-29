import {StrictMode} from 'react';
import {createRoot} from 'react-dom/client';
import {App} from './App.tsx';
import './style.css';
import './desktopShell.css';
import './editorialTheme.css';
import './minimalEditorial.css';
createRoot(document.getElementById('root')!).render(<StrictMode><App/></StrictMode>);
