# PyNOTES
PyNOTES (NTU Optimization Technical Evaluation toolS) is an useful packages for various optimization technique tools(eg. simulator-based (Aspen Plus), equation-oriented).

Specifically, Simulated annealing (SA), Particle Swarm Optimization (PSO), and Bayesian Optimization (BO) are for single objective optimization. Fuzzy, and NSGA2, on the other hand, are for multi-objective optimization. 

Other files, such Economic.py, Get_variable.py, can cooperate with Aspen Plus to perform optimization.

## Installation
```bash
pip install -r requirements.txt
```
For IDAES (any operating system):
```bash
pip install -e ".[idaes]"
idaes get-extensions
```

## Simulators
| | Aspen Plus | IDAES |
|---|---|---|
| Needs | Windows, Aspen Plus, pywin32 | idaes-pse, IPOPT |
| Link | Aspen_commander.py, Aspen_reader.py, Get_variable.py | Idaes_commander.py |
| Units | Units.py: degC, barg, kW, m, m2, m3, m3/s | the same |
| Total annual cost | TAC_cal, cost_report in Aspen_commander.py | TAC_cal, cost_report in Idaes_economics.py |
| Techno-economic analysis | Report.py, from either cost_report | the same |
| Optimization | your script with Pso.py, SA.py, ... | Idaes_optimize.py, same algorithms plus IPOPT |
| Example | Examples/Simulator-oriented optimization | Examples/IDAES-oriented optimization |

## Agent skills
`.claude/skills/` has instructions for coding agents such as Claude Code: `pynotes-idaes`,
`pynotes-aspen` and `pynotes-tea`. The agent uses `python -m Pynotes.Idaes_cli`, which prints JSON.

## Acknwoledge
The primary developer is Hsuan-Han Chiu with support from the following contributors.

Bor-Yih Yu (National Taiwan University)

Shiau-Jeng Shen (National Taiwan University)

## References
1. Turton, R., et al., Analysis, synthesis and design of chemical processes. 2008: Pearson 
   Education.
2. J. Kennedy and R. Eberhart, "Particle swarm optimization," Proceedings of ICNN'95 - 
   International Conference on Neural Networks, Perth, WA, Australia, 1995, pp. 1942-1948 vol.4
3. D. Bertsimas and J. Tsitsiklis. "Simulated Annealing." Statist. Sci. 8 (1) 10 - 15, 
   February, 1993.
4. K. Deb, A. Pratap, S. Agarwal, and T. Meyarivan. A fast and elitist multiobjective 
   genetic algorithm: nsga-II. Trans. Evol. Comp, 6(2):182–197, April 2002.
5. Pelikan, M. Bayesian Optimization Algorithm. In: Hierarchical Bayesian Optimization 
   Algorithm. Studies in Fuzziness and Soft Computing, vol 170. Springer, Berlin, Heidelberg.