import type { ComponentProps } from 'react'
import { cn } from './cn'

export function NeoCard({ className, ...props }: ComponentProps<'div'>) {
  return <div className={cn('neo-card', className)} {...props} />
}

const buttons = {
  primary: 'bg-neo-green hover:bg-green-400 text-black',
  secondary: 'bg-neo-yellow hover:bg-yellow-300 text-black',
  ghost: 'bg-transparent shadow-none hover:shadow-neo-sm active:translate-y-0',
}

type ButtonProps = ComponentProps<'button'> & { variant?: keyof typeof buttons }

export function NeoButton({ className, variant = 'primary', ...props }: ButtonProps) {
  return <button className={cn('neo-button', buttons[variant], className)} {...props} />
}

const badges = {
  neutral: '',
  success: 'bg-neo-green/90 text-black border-black',
  warning: 'bg-neo-yellow/90 text-black border-black',
  error: 'bg-neo-pink/90 text-white border-black',
  info: 'bg-neo-cyan/90 text-black border-black',
}

type BadgeProps = ComponentProps<'span'> & { variant?: keyof typeof badges }

export function NeoBadge({ className, variant = 'neutral', ...props }: BadgeProps) {
  return <span className={cn('neo-badge', badges[variant], className)} {...props} />
}
