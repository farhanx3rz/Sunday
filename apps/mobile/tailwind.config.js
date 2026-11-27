/** @type {import('tailwindcss').Config} */
export default {
  darkMode: ['class'],
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        border: 'hsl(var(--border))',
        input: 'hsl(var(--input))',
        ring: 'hsl(var(--ring))',
        background: 'hsl(var(--background))',
        foreground: 'hsl(var(--foreground))',
        primary: {
          DEFAULT: 'hsl(var(--primary))',
          foreground: 'hsl(var(--primary-foreground))',
        },
        secondary: {
          DEFAULT: 'hsl(var(--secondary))',
          foreground: 'hsl(var(--secondary-foreground))',
        },
        destructive: {
          DEFAULT: 'hsl(var(--destructive))',
          foreground: 'hsl(var(--destructive-foreground))',
        },
        muted: {
          DEFAULT: 'hsl(var(--muted))',
          foreground: 'hsl(var(--muted-foreground))',
        },
        accent: {
          DEFAULT: 'hsl(var(--accent))',
          foreground: 'hsl(var(--accent-foreground))',
        },
        popover: {
          DEFAULT: 'hsl(var(--popover))',
          foreground: 'hsl(var(--popover-foreground))',
        },
        card: {
          DEFAULT: 'hsl(var(--card))',
          foreground: 'hsl(var(--card-foreground))',
        },
        surface: '#141415',
        'surface-dim': '#0f0f10',
        'surface-bright': '#232325',
        'surface-container-lowest': '#0f0f10',
        'surface-container-low': '#141415',
        'surface-container': '#19191b',
        'surface-container-high': '#232325',
        'surface-container-highest': '#2b2b2e',
        'on-surface': '#ededed',
        'on-surface-variant': '#a1a1a6',
        'primary-container': '#f5a623',
        'on-primary': '#141415',
        'tertiary': '#4cc38a',
        error: '#e5484d',
        outline: '#85858b',
        'outline-variant': 'rgba(237, 237, 237, 0.08)',
        sunday: {
          bg: '#141415',
          surface: '#19191b',
          elevated: '#232325',
          border: 'rgba(237, 237, 237, 0.08)',
          cyan: '#38bdf8',
          blue: '#38bdf8',
          orange: '#f5a623',
          amber: '#f5a623',
          emerald: '#4cc38a',
          text: '#ededed',
          muted: '#85858b',
        },
      },
      fontFamily: {
        display: ['"Inter"', 'system-ui', '-apple-system', 'Segoe UI', 'Roboto', 'sans-serif'],
        sans: ['"Inter"', 'system-ui', '-apple-system', 'Segoe UI', 'Roboto', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
      borderRadius: {
        lg: 'var(--radius)',
        md: 'calc(var(--radius) - 2px)',
        sm: 'calc(var(--radius) - 4px)',
      },
      transitionTimingFunction: {
        sunday: 'cubic-bezier(0.22, 1, 0.36, 1)',
      },
    },
  },
  plugins: [],
}
