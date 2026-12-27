import { flushSync } from "react-dom";
import { useEffect, useState, type ReactNode } from "react";
import {
  ChevronLeft,
  ChevronRight,
  ChevronsUpDown,
  Columns3,
  Ellipsis,
  Search,
} from "lucide-react";
import {
  useReactTable,
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  type ColumnDef,
} from "@tanstack/react-table";
import { Button } from "@/ui/button";
import { Input } from "@/ui/input";
import { Card } from "@/ui/card";
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuCheckboxItem,
} from "@/ui/dropdown-menu";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/ui/sheet";
import { timestamp } from "@/shared";
import { cn } from "@/utils";

type Field<T> = {
  key: keyof T & string;
  label: string;
  render?: (item: T) => ReactNode;
  numeric?: boolean;
};
type Props<T> = {
  title: string;
  rows: T[];
  fields: Field<T>[];
  empty: string;
  identify?: (item: T) => string;
  detail?: (item: T) => ReactNode;
  action?: (item: T) => ReactNode;
};

export function Records<T>({
  title,
  rows,
  fields,
  empty,
  identify = JSON.stringify,
  detail,
  action,
}: Props<T>) {
  // A sheet follows the same record across polls, never its previous row index.
  const [selected, setSelected] = useState<string>();
  const selection = selected && rows.find((row) => identify(row) === selected);
  useEffect(() => {
    if (!selection) setSelected(undefined);
  }, [selection]);
  const [query, setQuery] = useState("");
  const columns: ColumnDef<T>[] = fields.map((field) => ({
    id: field.key,
    header: field.label,
    accessorFn: (item) => item[field.key],
    cell: ({ row }) =>
      field.render
        ? field.render(row.original)
        : String(row.original[field.key] ?? "—"),
    sortingFn: field.numeric
      ? (a, b) => Number(a.original[field.key]) - Number(b.original[field.key])
      : "alphanumeric",
  }));
  const table = useReactTable({
    data: rows,
    columns,
    state: { globalFilter: query },
    onGlobalFilterChange: setQuery,
    getCoreRowModel: getCoreRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    getSortedRowModel: getSortedRowModel(),
    autoResetPageIndex: false,
  });
  const [printing, setPrinting] = useState(false);
  useEffect(() => {
    // Native print preview captures the DOM synchronously after beforeprint.
    function showFiltered() {
      flushSync(() => setPrinting(true));
    }
    function restore() {
      setPrinting(false);
    }
    window.addEventListener("beforeprint", showFiltered);
    window.addEventListener("afterprint", restore);
    return () => {
      window.removeEventListener("beforeprint", showFiltered);
      window.removeEventListener("afterprint", restore);
    };
  }, []);
  const displayed = printing
    ? table.getPrePaginationRowModel().rows
    : table.getRowModel().rows;
  const page = table.getState().pagination.pageIndex;
  const pageCount = table.getPageCount();
  useEffect(() => {
    if (page > 0 && page >= pageCount)
      table.setPageIndex(Math.max(0, pageCount - 1));
  }, [page, pageCount, table]);
  return (
    <Card className="min-w-0 gap-0 overflow-hidden py-0 shadow-none">
      <div className="flex min-h-15 flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-5">
        <h2>{title}</h2>
        {printing && query && <p>Filtered by {query}</p>}
        {rows.length > 0 && (
          <div className="flex items-center gap-2">
            <div className="relative">
              <Search className="absolute top-2.5 left-3 size-4 text-muted-foreground" />
              <Input
                type="search"
                className="w-36 pl-9 sm:w-48"
                placeholder="Filter…"
                aria-label={"Filter " + title}
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  table.setPageIndex(0);
                }}
              />
            </div>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="outline"
                  size="icon"
                  aria-label={"Choose columns for " + title}
                >
                  <Columns3 />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {table.getAllColumns().map((col) => (
                  <DropdownMenuCheckboxItem
                    key={col.id}
                    checked={col.getIsVisible()}
                    disabled={
                      col.getIsVisible() &&
                      table.getVisibleLeafColumns().length === 1
                    }
                    onCheckedChange={(v) => col.toggleVisibility(v)}
                  >
                    {String(col.columnDef.header)}
                  </DropdownMenuCheckboxItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        )}
      </div>
      {rows.length === 0 ? (
        <p className="border-t px-5 py-6 text-muted-foreground">{empty}</p>
      ) : (
        <div className="relative min-w-0 overflow-x-auto">
          <table className="w-full text-left text-[13px] whitespace-nowrap print:table-fixed print:text-[8pt] print:whitespace-normal print:wrap-anywhere">
            <caption className="sr-only">{title}</caption>
            <thead className="bg-muted/55 text-xs text-muted-foreground">
              {table.getHeaderGroups().map((group) => (
                <tr className="border-y" key={group.id}>
                  {group.headers.map((header) => (
                    <th
                      key={header.id}
                      className={cn(
                        "px-4 font-medium",
                        fields.find((f) => f.key === header.column.id)
                          ?.numeric && "text-right",
                      )}
                      aria-sort={
                        header.column.getIsSorted() === "desc"
                          ? "descending"
                          : header.column.getIsSorted() === "asc"
                            ? "ascending"
                            : "none"
                      }
                    >
                      <button
                        className="inline-flex h-10 items-center gap-1 hover:text-foreground"
                        onClick={header.column.getToggleSortingHandler()}
                      >
                        {String(header.column.columnDef.header)}
                        {header.column.getIsSorted() ? (
                          header.column.getIsSorted() === "desc" ? (
                            "↓"
                          ) : (
                            "↑"
                          )
                        ) : (
                          <ChevronsUpDown className="size-3" />
                        )}
                      </button>
                    </th>
                  ))}
                  <th>
                    <span className="sr-only">Details</span>
                  </th>
                </tr>
              ))}
            </thead>
            <tbody>
              {displayed.map((row) => (
                <tr
                  key={row.id}
                  className="border-b last:border-b-0 hover:bg-muted/40"
                >
                  {row.getVisibleCells().map((cell) => (
                    <td
                      className={cn(
                        "px-4 py-2",
                        fields.find((f) => f.key === cell.column.id)?.numeric &&
                          "text-right font-mono",
                        cell.column.id === "detail" &&
                          "min-w-60 whitespace-normal wrap-anywhere",
                      )}
                      key={cell.id}
                    >
                      {flexRender(
                        cell.column.columnDef.cell,
                        cell.getContext(),
                      )}
                    </td>
                  ))}
                  <td className="px-3 py-1">
                    <div className="flex justify-end gap-1">
                      {action?.(row.original)}
                      <Button
                        size="icon"
                        variant="ghost"
                        aria-label={
                          "View " + title + " record " + (row.index + 1)
                        }
                        onClick={() => setSelected(identify(row.original))}
                      >
                        <Ellipsis />
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!table.getRowModel().rows.length && (
            <p className="p-5 text-muted-foreground">No matching records.</p>
          )}
        </div>
      )}
      {!printing && (pageCount > 1 || page > 0) && (
        <div className="flex items-center justify-end gap-2 border-t px-3 py-2 text-xs">
          Page {page + 1} of {Math.max(1, pageCount)}
          <Button
            variant="outline"
            size="icon"
            aria-label="Previous page"
            disabled={!table.getCanPreviousPage()}
            onClick={() => table.previousPage()}
          >
            <ChevronLeft />
          </Button>
          <Button
            variant="outline"
            size="icon"
            aria-label="Next page"
            disabled={!table.getCanNextPage()}
            onClick={() => table.nextPage()}
          >
            <ChevronRight />
          </Button>
        </div>
      )}
      <Sheet
        open={!!selection}
        onOpenChange={(open) => {
          if (!open) setSelected(undefined);
        }}
      >
        <SheetContent
          className="overflow-y-auto p-5 wrap-anywhere"
          aria-describedby={undefined}
        >
          <SheetHeader className="px-0">
            <SheetTitle>{title}</SheetTitle>
          </SheetHeader>
          {selection && (
            <>
              <dl className="divide-y">
                {fields.map((field) => (
                  <div
                    className="flex justify-between gap-3 py-3"
                    key={field.key}
                  >
                    <dt className="shrink-0 text-muted-foreground">
                      {field.label}
                    </dt>
                    <dd className="text-right">
                      {field.render
                        ? field.render(selection)
                        : String(selection[field.key] ?? "—")}
                    </dd>
                  </div>
                ))}
              </dl>
              {detail?.(selection)}
              {action?.(selection)}
            </>
          )}
        </SheetContent>
      </Sheet>
    </Card>
  );
}

export function Journal({
  events,
}: {
  events: { at: string; action: string; detail: string }[];
}) {
  return (
    <Records
      title="Recent activity"
      rows={events}
      empty="No recorded activity."
      fields={[
        { key: "at", label: "Time", render: (e) => timestamp(e.at) },
        { key: "action", label: "Action" },
        { key: "detail", label: "Details" },
      ]}
    />
  );
}
