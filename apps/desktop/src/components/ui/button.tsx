import * as React from 'react'
import { cva, type VariantProps } from 'class-variance-authority'
import { cn } from '../../lib/utils'

export const buttonVariants = cva(
  'inline-flex items-center justify-center gap-2 rounded-lg font-medium whitespace-nowrap select-none cursor-pointer transition-[background-color,border-color,color,transform,opacity] duration-150 ease-sunday focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-45 [&_svg]:pointer-events-none [&_svg]:shrink-0',
  {
    variants: {
      variant: {
        default:
          'bg-primary text-primary-foreground border border-transparent hover:bg-white active:scale-[0.98]',
        secondary:
          'bg-secondary text-secondary-foreground border border-white/[0.12] hover:bg-[#2a2a2d] hover:border-white/[0.18] active:scale-[0.98]',
        outline:
          'bg-transparent text-foreground border border-white/[0.12] hover:bg-secondary hover:border-white/[0.18] active:scale-[0.98]',
        ghost:
          'bg-transparent text-muted-foreground border border-transparent hover:bg-secondary hover:text-foreground active:scale-[0.98]',
        destructive:
          'bg-destructive/15 text-[#f28b8f] border border-destructive/30 hover:bg-destructive/25 hover:text-white active:scale-[0.98]',
        accent:
          'bg-accent text-accent-foreground border border-transparent hover:bg-[#f8c35c] active:scale-[0.98]',
        positive:
          'bg-positive/15 text-positive border border-positive/30 hover:bg-positive/25 active:scale-[0.98]',
        online:
          'bg-online/15 text-online border border-online/30 hover:bg-online/25 active:scale-[0.98]',
      },
      size: {
        default: 'h-9 px-4 text-[13px]',
        sm: 'h-8 px-3 text-[12.5px]',
        lg: 'h-10 px-5 text-[14px]',
        icon: 'size-8 p-0',
        'icon-sm': 'size-7 p-0',
      },
    },
    defaultVariants: {
      variant: 'default',
      size: 'default',
    },
  },
)

export type ButtonVariant = NonNullable<VariantProps<typeof buttonVariants>['variant']>
export type ButtonSize = NonNullable<VariantProps<typeof buttonVariants>['size']>

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, type = 'button', ...props }, ref) => (
    <button
      ref={ref}
      type={type}
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  ),
)
Button.displayName = 'Button'
