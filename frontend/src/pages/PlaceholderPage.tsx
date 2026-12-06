import { Clock } from "lucide-react";

export function PlaceholderPage({
  step,
  description,
}: {
  step: string;
  description: string;
}) {
  return (
    <div className="max-w-2xl mx-auto mt-8 rounded-xl border border-slate-200 bg-white p-8 text-center">
      <div className="inline-flex h-12 w-12 items-center justify-center rounded-full bg-slate-100 text-slate-600 mb-4">
        <Clock className="h-6 w-6" aria-hidden="true" />
      </div>
      <span className="inline-block rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-800 mb-2">
        Coming next
      </span>
      <h1 className="text-xl font-semibold text-slate-900">{step}</h1>
      <p className="mt-2 text-sm text-slate-600">{description}</p>
    </div>
  );
}
