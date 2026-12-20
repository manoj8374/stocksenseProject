import { Button } from "@/components/ui/button";
import { useLocation, useNavigate } from "react-router-dom";
import { cn } from "@/lib/utils";
import { menuItems } from "./Sidebar";

export function Navbar() {
  const navigate = useNavigate();
  const location = useLocation();

  return (
    <nav className="fixed top-0 w-full z-50 glass border-b border-white/20">
      <div className="container mx-auto px-4 h-16 flex items-center justify-between">
        <h1 className="text-xl font-bold cursor-pointer lg:invisible" onClick={() => navigate("/")}>
          StockSense
        </h1>

        {/* The sidebar is hidden on small screens, so every page is reachable from here. */}
        <div className="flex items-center space-x-1">
          {menuItems.map((item) => {
            const Icon = item.icon;
            return (
              <Button
                key={item.path}
                variant="ghost"
                size="icon"
                title={item.label}
                aria-label={item.label}
                className={cn(location.pathname === item.path && "bg-primary/20")}
                onClick={() => navigate(item.path)}
              >
                <Icon className="h-5 w-5" />
              </Button>
            );
          })}
        </div>
      </div>
    </nav>
  );
}
