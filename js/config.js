// js/config.js
// Supabase Project URL and Anon API Key (reused from Ekayan Bridge configuration)
const supabaseUrl = 'https://xzbnlvqeesxwtidsupvy.supabase.co';
const supabaseKey = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Inh6Ym5sdnFlZXN4d3RpZHN1cHZ5Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODU1NzUzODIsImV4cCI6MjEwMTE1MTM4Mn0.mU1iW3l66zb7eixpf4KqwEntCcyG90MnFNzmW74oeO4';

// Set to true when you want to switch from LocalStorage to Supabase cloud database
const USE_SUPABASE = true;

// Safe initialization that won't throw if script tag is missing
const supabaseClient = (USE_SUPABASE && supabaseUrl && supabaseKey && window.supabase) 
  ? window.supabase.createClient(supabaseUrl, supabaseKey) 
  : null;

window.USE_SUPABASE = USE_SUPABASE;
window.supabaseClient = supabaseClient;

// Route API requests from Vercel static frontend to the Render Flask backend
const API_BASE_URL = (
  window.location.hostname === 'ekayan-info-portal.vercel.app' ||
  window.location.hostname.endsWith('.vercel.app')
) ? 'https://ekayan-infoportal-2.onrender.com' : '';
window.API_BASE_URL = API_BASE_URL;
window.apiUrl = function(path) {
  return `${API_BASE_URL}${path}`;
};

// Shared XSS escaping & URL scheme sanitization helpers
window.escapeHtml = function(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
    .replace(/`/g, '&#96;');
};

window.sanitizeHttpUrl = function(rawUrl) {
  if (rawUrl == null) return '';
  const trimmed = String(rawUrl).trim();
  if (!trimmed || trimmed === '#' || /\s/.test(trimmed)) return '';

  const hasExplicitScheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed);
  let candidate = trimmed;
  if (!hasExplicitScheme) {
    // Only normalize scheme-less values that look like a real hostname (e.g. erp.awesindia.edu.in)
    if (!/^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+(:[0-9]{1,5})?(\/.*)?$/.test(trimmed)) {
      return '';
    }
    candidate = `https://${trimmed}`;
  }

  try {
    const parsed = new URL(candidate);
    if ((parsed.protocol === 'http:' || parsed.protocol === 'https:') && parsed.hostname) {
      return parsed.href;
    }
  } catch (e) {}
  return '';
};
