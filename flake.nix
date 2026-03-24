{
  description = "TCGplayer Cost Basis Calculator development environment";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        python = pkgs.python312;
      in
      {
        devShells.default = pkgs.mkShell {
          packages = [
            (python.withPackages (ps: [
              ps.requests
              ps.beautifulsoup4
              ps.pandas
              ps.lxml
            ]))
          ];

          shellHook = ''
            echo "TCGplayer Cost Basis Calculator Dev Environment"
            echo "================================================"
            echo ""
            echo "Usage:"
            echo "  1. Export cookies from browser (EditThisCookie/Cookie-Editor)"
            echo "  2. python tcg_cost_basis.py orders.csv --cookies cookies.json"
            echo ""
            echo "Run: python tcg_cost_basis.py --help"
          '';
        };
      }
    );
}
