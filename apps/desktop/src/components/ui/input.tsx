import * as React from 'react'
import { cn } from '../../lib/utils'

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, type = 'text', ...props }, ref) => (
    <input
      ref={ref}
      type={type}
      className={cn(
        'flex h-9 w-full rounded-lg border border-border bg-sidebar px-3 py-2 text-[13.5px] text-foreground placeholder:text-muted-foreground transition-[border-color,background-color] duration-150 ease-sunday hover:border-white/[0.16] focus-visible:outline-none focus-visible:border-white/[0.3] disabled:cursor-not-allowed disabled:opacity-50 aria-[invalid=true]:border-destructive/60',
        className,
      )}
      {...props}
    />
  ),
)
Input.displayName = 'Input'
