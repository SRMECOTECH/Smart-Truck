import type { LucideIcon, } from 'lucide-react';
import type { ReactNode } from 'react';

interface Props {
  title: string;
  icon?: LucideIcon;
  iconColor?: string;
  explain?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}

/** Standard dashboard card: title + optional explainer + chart body. */
export default function ChartCard({ title, icon: Icon, iconColor = 'text-blue-400', explain, actions, children, className = '' }: Props) {
  return (
    <div className={`bg-gray-900 rounded-xl border border-gray-800 p-5 ${className}`}>
      <div className="flex items-start justify-between gap-3 mb-1">
        <h2 className="text-base font-semibold text-white flex items-center gap-2">
          {Icon && <Icon className={`w-[18px] h-[18px] ${iconColor}`} />} {title}
        </h2>
        {actions}
      </div>
      {explain && <p className="text-xs text-gray-500 mb-4">{explain}</p>}
      {!explain && <div className="mb-3" />}
      {children}
    </div>
  );
}
