package proxy

import "net/http"

type Router struct {
    routes map[string][]http.Handler
}

func NewRouter() *Router {
    return &Router{
        routes: make(map[string][]http.Handler),
    }
}

func (r *Router) Register(path string, handler http.Handler) {
    r.routes[path] = append(r.routes[path], handler)
}

func (r *Router) ServeHTTP(w http.ResponseWriter, req *http.Request) {
    path := req.URL.Path
    candidates := r.routes[path]

    primary := candidates[0]
    primary.ServeHTTP(w, req)
}
