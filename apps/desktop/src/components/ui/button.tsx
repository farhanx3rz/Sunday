import * as React from 'react'
import { cn } from '../../lib/utils'

export type ButtonVariant = 'default' | 'secondary' | 'outline' | 'ghost' | 'destructive'
export type ButtonSize = 'default' | 'sm' | 'lg' | 'icon'

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant
  size?: ButtonSize
}

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  default: 'sunday-btn-primary',
  secondary: 'sunday-btn-secondary',
  outline:
    'border border-white/[0.13] bg-white/[0.025] text-foreground tracking-[-0.012em] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] hover:bg-white/[0.07] hover:border-white/[0.22] active:scale-[0.97]',
  ghost:
    'text-muted-foreground tracking-[-0.012em] hover:bg-white/[0.06] hover:text-foreground active:scale-[0.97]',
  destructive:
    'bg-destructive/15 text-[#ff9b8e] border border-destructive/35 tracking-[-0.012em] shadow-[inset_0_1px_0_rgba(255,155,142,0.14)] hover:bg-destructive/25 hover:text-white active:scale-[0.97]',
}

const SIZE_CLASSES: Record<ButtonSize, string> = {
  default: 'h-9 px-4 py-2 text-[13px]',
  sm: 'h-8 px-3 text-[12.5px]',
  lg: 'h-10 px-5 text-[14px]',
  icon: 'size-8 p-0',
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant = 'default', size = 'default', type = 'button', ...props }, ref) => (
    <button
      ref={ref}
      type={type}
      className={cn(
        'inline-flex items-center justify-center gap-2 rounded-lg font-medium whitespace-nowrap select-none cursor-pointer transition-[background-color,border-color,color,transform,opacity] duration-150 ease-sunday focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-45 [&_svg]:pointer-events-none [&_svg]:shrink-0',
        VARIANT_CLASSES[variant],
        SIZE_CLASSES[size],
        className,
      )}
      {...props}
    />
  ),
)
Button.displayName = 'Button'
