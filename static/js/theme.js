/* Early theme & sidebar state hydration to avoid layout/color flash */
(function () {
    try {
        var savedTheme = localStorage.getItem("hsms-theme");
        var prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
        var theme = savedTheme === "dark" || savedTheme === "light" ? savedTheme : (prefersDark ? "dark" : "light");
        document.documentElement.setAttribute("data-theme", theme);

        if (localStorage.getItem("hsms-sidebar-collapsed") === "1") {
            document.documentElement.setAttribute("data-sidebar", "collapsed");
        }
    } catch (e) {
        document.documentElement.setAttribute("data-theme", "light");
    }
})();
