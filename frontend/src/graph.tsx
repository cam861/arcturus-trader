import { useMemo } from "react";
import { Graph, layout } from "@dagrejs/dagre";
import {
  ReactFlow,
  Background,
  Controls,
  Position,
  Handle,
  MarkerType,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import type { DecisionStep } from "@/trading";
import { Status } from "@/shared";
import { cn } from "@/utils";

type StepNode = Node<
  { step: DecisionStep; onSelect: (step: DecisionStep) => void },
  "step"
>;
function Step({ data }: NodeProps<StepNode>) {
  const { step } = data;
  return (
    <div>
      <Handle position={Position.Left} type="target" />
      <button
        onClick={() => data.onSelect(step)}
        className={cn(
          "grid text-left h-28 w-60 cursor-pointer gap-1 rounded-lg border bg-card p-3 text-sm shadow-sm hover:border-ring",
          step.status.toLowerCase() === "skipped" && "opacity-65",
        )}
      >
        <span className="truncate font-semibold">{step.label}</span>
        <Status status={step.status} />
        <span className="line-clamp-2 text-xs text-muted-foreground">
          {step.reason}
        </span>
      </button>
      <Handle position={Position.Right} type="source" />
    </div>
  );
}
const nodeTypes = { step: Step };
function position(
  steps: DecisionStep[],
  onSelect: (step: DecisionStep) => void,
) {
  const graph = new Graph().setGraph({
    rankdir: "LR",
    nodesep: 28,
    ranksep: 54,
  });
  const links = steps.filter(
    (s) => s.parent && steps.some((p) => p.id === s.parent),
  );
  for (const step of steps) graph.setNode(step.id, { width: 240, height: 112 });
  for (const step of links) graph.setEdge(step.parent!, step.id, {});
  layout(graph);
  const nodes: StepNode[] = steps.map((step) => {
    const { x, y } = graph.node(step.id);
    return {
      id: step.id,
      type: "step",
      data: { step, onSelect },
      ariaLabel: step.label + " · " + step.status,
      position: { x: x - 120, y: y - 56 },
    };
  });
  const edges = links.map((step) => ({
    id: "to-" + step.id,
    source: step.parent!,
    target: step.id,
    markerEnd: { type: MarkerType.ArrowClosed },
  }));
  return { nodes, edges };
}
export default function DecisionGraph({
  steps,
  onSelect,
}: {
  steps: DecisionStep[];
  onSelect: (step: DecisionStep) => void;
}) {
  const graph = useMemo(() => position(steps, onSelect), [steps, onSelect]);
  return (
    <div className="h-96 min-w-0 overflow-hidden rounded-lg border bg-background">
      <ReactFlow
        {...graph}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ maxZoom: 1 }}
        colorMode={
          document.documentElement.classList.contains("dark") ? "dark" : "light"
        }
        nodesConnectable={false}
        nodesDraggable={false}
        edgesFocusable={false}
        deleteKeyCode={null}
        nodesFocusable={false}
      >
        <Background color="var(--border)" />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
