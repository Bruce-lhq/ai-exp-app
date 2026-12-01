import sys
from ai_exp_remote.rpc import main
if len(sys.argv)<2 or sys.argv[1]=='rpc':main()
elif sys.argv[1]=='rpc-stream':
    from ai_exp_remote.rpc import stream_main
    stream_main()
elif sys.argv[1]=='daemon':
    from ai_exp_remote.runtime import daemon
    daemon(sys.argv[2])
elif sys.argv[1]=='attempt':
    from ai_exp_remote.runner import execute_attempt
    execute_attempt(sys.argv[2])
elif sys.argv[1]=='same-gpu-eval':
    from ai_exp_remote.same_gpu_eval_entry import main
    main(sys.argv[2])
else:raise SystemExit('Unknown command')
