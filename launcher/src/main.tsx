import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import './styles.css';

const container = document.getElementById('root');
if (!container) {
  throw new Error('Elemento #root não encontrado no index.html');
}

// `React.StrictMode` mantem o comportamento de desenvolvimento consistente.
createRoot(container).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
